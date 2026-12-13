"""Panel administracyjny /admin i publiczna aktywacja konta /aktywuj.

Bezpieczeństwo:
- /admin tylko z sieci z [panel].sieci (+ nginx blokuje /admin z internetu) i tylko dla kont z admin = true,
- sesja: losowy token w ciasteczku HttpOnly/SameSite=Strict (hash w SQLite), CSRF na każdym POST,
- administrator NIE zna haseł pracowników: wysyła jednorazowy link aktywacyjny, pracownik sam ustawia hasło.
"""
from __future__ import annotations

import ipaddress
import json
import secrets
import time
from html import escape as e
from pathlib import Path
from urllib.parse import quote, urlencode

from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from .auth import LimitProb, Uzytkownicy
from .config import Config
from .konta import RepoKont, blad_hasla, generuj_haslo, hash_hasla, sprawdz_haslo
from .stan import Stan, h
from .wyglad import komunikat, strona

CIASTKO = "fbmcp_admin"
SESJA_S = 8 * 3600
NAGLOWKI = {
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                               "form-action 'self' mailto:; base-uri 'none'; frame-ancestors 'none'",
}


def _html(tresc: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(tresc, status_code=status, headers=NAGLOWKI)


def _czas(ts: float | None) -> str:
    if not ts:
        return "—"
    d = time.time() - ts
    if d < 120:
        return "przed chwilą"
    if d < 3600:
        return f"{int(d // 60)} min temu"
    if d < 86400:
        return f"{int(d // 3600)} h temu"
    return time.strftime("%Y-%m-%d", time.localtime(ts))


class Panel:
    def __init__(self, cfg: Config, uz: Uzytkownicy, stan: Stan):
        self.cfg = cfg
        self.uz = uz
        self.repo = RepoKont(cfg.plik_uzytkownikow)
        self.s = stan
        self.audyt_plik = Path(cfg.stan_dir) / "audyt.jsonl"
        self.sieci = [ipaddress.ip_network(n, strict=False) for n in cfg.panel_sieci]
        self.limit = LimitProb(max_prob=6, okno_s=900)

    # ---------- dostęp ----------
    def _ip_ok(self, request: Request) -> bool:
        try:
            ip = ipaddress.ip_address(request.client.host if request.client else "")
        except ValueError:
            return False
        return any(ip in n for n in self.sieci)

    def _sesja(self, request: Request) -> tuple[str, str] | None:
        tok = request.cookies.get(CIASTKO)
        if not tok:
            return None
        r = self.s.ex("select login, csrf from sesje_admin where hash = ? and wygasa > ?", h(tok), time.time())
        if not r:
            return None
        login, csrf = r[0]
        u = self.uz.pobierz(login)
        if not u or not u.admin:  # odebrano uprawnienia / zablokowano — sesja traci ważność
            self.s.ex("delete from sesje_admin where login = ?", login)
            return None
        return login, csrf

    async def _formularz(self, request: Request, csrf: str) -> dict | None:
        form = await request.form()
        if not secrets.compare_digest(str(form.get("csrf", "")), csrf):
            return None
        return {k: str(v) for k, v in form.items()}

    # ---------- /admin ----------
    async def admin(self, request: Request) -> Response:
        if not self._ip_ok(request):
            return _html(strona("Brak dostępu", '<div class="srodek"><div class="karta"><h1>Brak dostępu</h1>'
                                '<p class="sub">Panel jest dostępny tylko z sieci wewnętrznej (patrz [panel].sieci).</p></div></div>'), 403)
        sciezka = request.url.path.rstrip("/")
        if sciezka == "/admin/login" and request.method == "POST":
            return await self._login(request)
        ses = self._sesja(request)
        if ses is None:
            return _html(self._strona_logowania(""))
        login, csrf = ses
        if sciezka == "/admin/wyloguj" and request.method == "POST":
            f = await self._formularz(request, csrf)
            if f is not None:
                self.s.ex("delete from sesje_admin where hash = ?", h(request.cookies.get(CIASTKO, "")))
            r = RedirectResponse("/admin", status_code=303)
            r.delete_cookie(CIASTKO, path="/admin")
            return r
        if sciezka == "/admin/audyt":
            return _html(self._strona_audytu(login, csrf, request.query_params.get("login", "")))
        if request.method == "POST" and sciezka in ("/admin/dodaj", "/admin/akcja"):
            f = await self._formularz(request, csrf)
            if f is None:
                return _html(self._pulpit(login, csrf, "Formularz wygasł — odśwież stronę i spróbuj ponownie."), 400)
            return await (self._dodaj(login, csrf, f) if sciezka == "/admin/dodaj" else self._akcja(login, csrf, f))
        return _html(self._pulpit(login, csrf, request.query_params.get("k", ""),
                                  request.query_params.get("r", "ok")))

    async def _login(self, request: Request) -> Response:
        form = await request.form()
        login = str(form.get("login", "")).strip().lower()
        haslo = str(form.get("haslo", ""))
        ip = request.client.host if request.client else "?"
        if self.limit.zablokowany(ip, "admin:" + login):
            return _html(self._strona_logowania("Zbyt wiele nieudanych prób. Spróbuj za 15 minut."), 429)
        u = self.uz.pobierz(login)
        if not u or not u.admin or not sprawdz_haslo(haslo, u.haslo):
            self.limit.porazka(ip, "admin:" + login)
            return _html(self._strona_logowania("Nieprawidłowy login/hasło albo konto bez uprawnień administratora."), 401)
        tok, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        self.s.ex("insert into sesje_admin values(?,?,?,?)", h(tok), u.login, csrf, time.time() + SESJA_S)
        r = RedirectResponse("/admin", status_code=303)
        # panel działa tylko przez tunel SSH / LAN (po HTTP) — Secure tylko, gdy żądanie faktycznie przyszło po HTTPS
        r.set_cookie(CIASTKO, tok, max_age=SESJA_S, path="/admin", httponly=True, samesite="strict",
                     secure=request.url.scheme == "https")
        return r

    def _link_aktywacji(self, login: str, kto: str) -> tuple[str, float]:
        tok = secrets.token_urlsafe(32)
        self.s.nowe_zaproszenie(tok, login, self.cfg.zaproszenie_h * 3600, kto)
        return f"{self.cfg.public_url}/aktywuj?t={tok}", time.time() + self.cfg.zaproszenie_h * 3600

    async def _dodaj(self, admin: str, csrf: str, f: dict) -> Response:
        rola = f.get("rola", "")
        if rola not in self.cfg.role:
            return _html(self._pulpit(admin, csrf, "Nieznana rola."))
        haslo = generuj_haslo() if f.get("sposob") == "haslo" else ""
        try:
            u = self.repo.dodaj(f.get("login", ""), rola, f.get("imie", ""), f.get("email", ""),
                                admin=f.get("admin") == "tak", haslo_hash=hash_hasla(haslo) if haslo else "")
        except ValueError as ex:
            return _html(self._pulpit(admin, csrf, str(ex)))
        if haslo:
            return _html(self._strona_hasla(admin, csrf, u, haslo, nowe=True))
        link, wygasa = self._link_aktywacji(u["login"], admin)
        return _html(self._strona_zaproszenia(admin, csrf, u, link, wygasa, nowe=True))

    async def _akcja(self, admin: str, csrf: str, f: dict) -> Response:
        login, akcja = f.get("login", "").lower(), f.get("akcja", "")
        u = self.repo.pobierz(login)
        if u is None:
            return self._wroc("Nie ma takiego konta.", False)
        if login == admin and akcja in ("blokuj", "usun", "reset", "admin_nie"):
            return self._wroc("Nie możesz zablokować, usunąć, zresetować ani odebrać uprawnień własnemu kontu.", False)
        if akcja == "haslo":
            haslo = generuj_haslo()
            self.repo.zmien(login, haslo=hash_hasla(haslo))
            self.s.zuzyj_zaproszenie(login)
            n = self.s.wyloguj_wszedzie(login)
            info = (f"Poprzednie hasło przestało działać, zakończono sesji Claude: {n}."
                    + (" Panel zostaje zalogowany." if login == admin else ""))
            return _html(self._strona_hasla(admin, csrf, self.repo.pobierz(login), haslo, nowe=False, info=info))
        if akcja == "zaproszenie":
            link, wygasa = self._link_aktywacji(login, admin)
            return _html(self._strona_zaproszenia(admin, csrf, u, link, wygasa, nowe=not u["haslo"]))
        if akcja == "reset":
            self.repo.zmien(login, haslo="")
            n = self.s.wyloguj_wszedzie(login)
            link, wygasa = self._link_aktywacji(login, admin)
            return _html(self._strona_zaproszenia(admin, csrf, self.repo.pobierz(login), link, wygasa, nowe=False,
                                                  info=f"Hasło unieważnione, zakończono sesji: {n}."))
        if akcja == "rola":
            if f.get("rola") not in self.cfg.role:
                return self._wroc("Nieznana rola.", False)
            self.repo.zmien(login, rola=f["rola"])
            return self._wroc(f"{login}: rola zmieniona na {f['rola']} (działa od następnego zapytania).")
        if akcja == "blokuj":
            self.repo.zmien(login, aktywny=False)
            n = self.s.wyloguj_wszedzie(login)
            return self._wroc(f"{login}: zablokowano, zakończono sesji: {n}.")
        if akcja == "odblokuj":
            self.repo.zmien(login, aktywny=True)
            return self._wroc(f"{login}: odblokowano.")
        if akcja == "wyloguj":
            n = self.s.wyloguj_wszedzie(login)
            return self._wroc(f"{login}: zakończono sesji: {n} (musi połączyć się ponownie w Claude).")
        if akcja in ("admin_tak", "admin_nie"):
            self.repo.zmien(login, admin=akcja == "admin_tak")
            return self._wroc(f"{login}: {'nadano' if akcja == 'admin_tak' else 'odebrano'} uprawnienia administratora.")
        if akcja == "usun":
            self.repo.usun(login)
            self.s.wyloguj_wszedzie(login)
            self.s.zuzyj_zaproszenie(login)
            return self._wroc(f"{login}: konto usunięte.")
        return self._wroc("Nieznana akcja.", False)

    @staticmethod
    def _wroc(kom: str, ok: bool = True) -> Response:
        return RedirectResponse("/admin?" + urlencode({"k": kom, "r": "ok" if ok else "zly"}), status_code=303)

    # ---------- /aktywuj (publiczne) ----------
    async def aktywuj(self, request: Request) -> Response:
        if request.method == "GET":
            tok = request.query_params.get("t", "")
            login = self.s.zaproszenie(tok) if tok else None
            if not login:
                return _html(self._aktywacja_blad(), 400)
            return _html(self._aktywacja_formularz(tok, login, ""))
        form = await request.form()
        tok = str(form.get("t", ""))
        ip = request.client.host if request.client else "?"
        if self.limit.zablokowany("akt:" + ip):
            return _html(self._aktywacja_blad("Zbyt wiele prób. Spróbuj za 15 minut."), 429)
        login = self.s.zaproszenie(tok) if tok else None
        if not login:
            self.limit.porazka("akt:" + ip)
            return _html(self._aktywacja_blad(), 400)
        haslo, powt = str(form.get("haslo", "")), str(form.get("haslo2", ""))
        blad = blad_hasla(haslo, powt)
        if blad:
            return _html(self._aktywacja_formularz(tok, login, blad), 400)
        try:
            self.repo.zmien(login, haslo=hash_hasla(haslo))
        except ValueError:
            return _html(self._aktywacja_blad("To konto już nie istnieje."), 400)
        self.s.zuzyj_zaproszenie(login)
        self.s.wyloguj_wszedzie(login)
        return _html(self._aktywacja_ok(login))

    # ---------- treść wiadomości do pracownika ----------
    def tekst_zaproszenia(self, u: dict, link: str, wygasa: float) -> str:
        rola = self.cfg.role.get(u["rola"])
        do = time.strftime("%d.%m.%Y %H:%M", time.localtime(wygasa))
        return (
            f"Cześć {u['imie'].split(' ')[0]},\n\n"
            f"masz dostęp do bazy danych w Claude — konektor „{self.cfg.nazwa_konektora}” "
            f"(tylko odczyt, zakres: {rola.opis if rola else u['rola']}).\n\n"
            f"1. Ustaw swoje hasło (link jednorazowy, ważny do {do}):\n   {link}\n"
            f"   Twój login: {u['login']}\n\n"
            f"2. W aplikacji Claude na komputerze: Ustawienia → Konektory → „{self.cfg.nazwa_konektora}” → Połącz.\n"
            f"   Otworzy się strona logowania serwera — wpisz login i hasło z punktu 1.\n\n"
            f"3. W rozmowie upewnij się, że konektor jest włączony (ikona narzędzi pod polem wiadomości), "
            f"i zadaj pytanie, np.: „Którzy klienci złożyli najwięcej zamówień w 1993 roku?”\n\n"
            f"Hasła nie przekazuj nikomu — administrator go nie zna. W razie problemów odezwij się do mnie.\n"
        )

    def tekst_hasla(self, u: dict, haslo: str) -> str:
        rola = self.cfg.role.get(u["rola"])
        return (
            f"Cześć {u['imie'].split(' ')[0]},\n\n"
            f"masz dostęp do bazy danych w Claude — konektor „{self.cfg.nazwa_konektora}” "
            f"(tylko odczyt, zakres: {rola.opis if rola else u['rola']}).\n\n"
            f"Login: {u['login']}\nHasło: {haslo}\n\n"
            f"1. W aplikacji Claude na komputerze: Ustawienia → Konektory → „{self.cfg.nazwa_konektora}” → Połącz.\n"
            f"   Otworzy się strona logowania serwera — wpisz login i hasło powyżej.\n\n"
            f"2. W rozmowie upewnij się, że konektor jest włączony (ikona narzędzi pod polem wiadomości), "
            f"i zadaj pytanie, np.: „Którzy klienci złożyli najwięcej zamówień w 1993 roku?”\n\n"
            f"Zapisz hasło w menedżerze haseł i nie przekazuj go nikomu.\n"
        )

    # ---------- widoki ----------
    def _ramka(self, admin: str, csrf: str, tresc: str) -> str:
        return strona("Firebird SQL MCP · panel", f"""<header class="gora"><strong>Firebird SQL MCP · panel</strong>
<nav><a href="/admin">Pracownicy</a><a href="/admin/audyt">Audyt zapytań</a>
<span class="cichy">{e(admin)}</span>
<form method="post" action="/admin/wyloguj" style="margin:0"><input type="hidden" name="csrf" value="{e(csrf)}">
<button class="drugi maly">Wyloguj</button></form></nav></header><main>{tresc}</main>""")

    def _strona_logowania(self, blad: str) -> str:
        return strona("Firebird SQL MCP · panel", f"""<div class="srodek"><form class="karta" method="post" action="/admin/login">
<h1>Panel administracyjny</h1><p class="sub">Firebird SQL MCP — zarządzanie dostępami użytkowników.</p>
{komunikat(blad)}<label for="l">Login</label><input id="l" name="login" autocomplete="username" autocapitalize="none" required autofocus>
<label for="h">Hasło</label><input id="h" name="haslo" type="password" autocomplete="current-password" required>
<button class="pelny" type="submit">Zaloguj</button></form></div>""")

    def _opcje_rol(self, wybrana: str = "") -> str:
        return "".join(f'<option value="{e(n)}"{" selected" if n == wybrana else ""}>{e(r.opis)}</option>'
                       for n, r in self.cfg.role.items())

    def _pulpit(self, admin: str, csrf: str, kom: str = "", rodzaj: str = "zly") -> str:
        konta = sorted(self.repo.wczytaj(), key=lambda u: (not u["aktywny"], u["login"]))
        akt = self.s.aktywnosc()
        sesje = self.s.liczba_sesji()
        zapr = self.s.oczekujace_zaproszenia()
        wiersze = []
        for u in konta:
            lg = u["login"]
            if not u["aktywny"]:
                stan = '<span class="znak zly">zablokowane</span>'
            elif not u["haslo"]:
                stan = (f'<span class="znak ostr">czeka na aktywację</span><div class="cichy">link do '
                        f'{time.strftime("%d.%m %H:%M", time.localtime(zapr[lg]))}</div>' if lg in zapr
                        else '<span class="znak zly">link wygasł</span>')
            else:
                stan = '<span class="znak ok">aktywne</span>'
            if u["admin"]:
                stan += ' <span class="znak">admin</span>'
            ost, ile, logow = akt.get(lg, (None, 0, None))
            ukryty = f'<input type="hidden" name="csrf" value="{e(csrf)}"><input type="hidden" name="login" value="{e(lg)}">'

            def przycisk(akcja: str, tekst: str, klasa: str = "drugi", potw: str = "") -> str:
                js = f' onsubmit="return confirm(\'{e(potw)}\')"' if potw else ""
                return (f'<form method="post" action="/admin/akcja"{js}>{ukryty}'
                        f'<input type="hidden" name="akcja" value="{akcja}"><button class="{klasa} maly">{tekst}</button></form>')

            akcje = [przycisk("haslo", "Ustaw nowe hasło", "maly",
                              potw=f"Wygenerować nowe hasło dla {lg}? Obecne przestanie działać.")]
            if u["haslo"] and lg != admin:
                akcje.append(przycisk("reset", "Reset dostępu", potw=f"Unieważnić hasło {lg} i wysłać nowy link?"))
            elif not u["haslo"]:
                akcje.append(przycisk("zaproszenie", "Nowy link", "maly"))
            if sesje.get(lg):
                akcje.append(przycisk("wyloguj", "Wyloguj wszędzie"))
            if lg != admin:
                akcje.append(przycisk("blokuj", "Zablokuj", potw=f"Zablokować {lg}? Straci dostęp natychmiast.")
                             if u["aktywny"] else przycisk("odblokuj", "Odblokuj"))
                akcje.append(przycisk("admin_nie" if u["admin"] else "admin_tak",
                                      "Odbierz admina" if u["admin"] else "Nadaj admina"))
                akcje.append(przycisk("usun", "Usuń", "niebezp", potw=f"Usunąć konto {lg} na stałe?"))
            rola_form = (f'<form method="post" action="/admin/akcja" class="akcje">{ukryty}'
                         f'<input type="hidden" name="akcja" value="rola"><select name="rola" '
                         f'onchange="this.form.submit()" style="width:auto;padding:4px 6px">{self._opcje_rol(u["rola"])}'
                         f'</select></form>')
            wiersze.append(f"""<tr><td><strong>{e(u['imie'])}</strong><div class="cichy">{e(lg)}{' · ' + e(u['email']) if u['email'] else ''}</div></td>
<td>{rola_form}</td><td>{stan}</td>
<td>{_czas(ost)}<div class="cichy">zapytań: {ile or 0} · logowanie: {_czas(logow)}</div></td>
<td>{sesje.get(lg, 0)}</td><td><div class="akcje">{''.join(akcje)}</div>
<div style="margin-top:6px"><a class="cichy" href="/admin/audyt?login={quote(lg)}">audyt →</a></div></td></tr>""")
        tabela = "".join(wiersze) or '<tr><td colspan="6" class="cichy">Brak kont.</td></tr>'
        return self._ramka(admin, csrf, f"""{komunikat(kom, rodzaj)}
<section class="karta szeroka" style="width:100%;margin-bottom:18px"><h1>Dodaj pracownika</h1>
<p class="sub">Po dodaniu dostaniesz gotową wiadomość: z linkiem (pracownik sam ustawia hasło — Ty go nie znasz)
albo z wygenerowanym hasłem (pokazanym tylko raz).</p>
<form method="post" action="/admin/dodaj"><input type="hidden" name="csrf" value="{e(csrf)}"><div class="siatka">
<div><label>Imię i nazwisko</label><input name="imie" required></div>
<div><label>Login</label><input name="login" required pattern="[a-z0-9][a-z0-9._-]{{1,39}}" placeholder="jan.kowalski" autocapitalize="none"></div>
<div><label>E-mail (opcjonalnie)</label><input name="email" type="email"></div>
<div><label>Rola</label><select name="rola">{self._opcje_rol(next(iter(self.cfg.role), ""))}</select></div>
<div><label>Dostęp</label><select name="sposob"><option value="link">link — pracownik sam ustawia hasło</option>
<option value="haslo">wygeneruj hasło teraz</option></select></div>
<div><label><input type="checkbox" name="admin" value="tak" style="width:auto"> administrator panelu</label>
<button type="submit">Dodaj pracownika</button></div></div></form></section>
<h2>Pracownicy ({len(konta)})</h2><div class="tabela"><table><thead><tr><th>Pracownik</th><th>Rola</th><th>Stan</th>
<th>Ostatnio</th><th>Sesje</th><th>Akcje</th></tr></thead><tbody>{tabela}</tbody></table></div>
<p class="cichy">Zmiany ról i blokady działają od następnego zapytania pracownika — bez restartu serwera.</p>""")

    def _strona_zaproszenia(self, admin: str, csrf: str, u: dict, link: str, wygasa: float, nowe: bool,
                            info: str = "") -> str:
        tekst = self.tekst_zaproszenia(u, link, wygasa)
        temat = f"Dostęp do bazy danych w Claude — {self.cfg.nazwa_konektora}"
        mailto = (f'<a class="przycisk" href="mailto:{quote(u["email"])}?subject={quote(temat)}&body={quote(tekst)}">'
                  f'Otwórz e-mail do {e(u["email"])}</a>' if u.get("email") else "")
        return self._ramka(admin, csrf, f"""<section class="karta szeroka" style="width:100%">
{komunikat(info, "ostr")}<h1>{'Konto utworzone' if nowe else 'Nowy link aktywacyjny'}: {e(u['imie'])} ({e(u['login'])})</h1>
<p class="sub">Link jest jednorazowy i ważny do {time.strftime('%d.%m.%Y %H:%M', time.localtime(wygasa))}.
<strong>Pokazujemy go tylko teraz</strong> — skopiuj wiadomość i wyślij pracownikowi (e-mail, Teams).</p>
<label>Wiadomość dla pracownika</label><textarea id="msg" readonly>{e(tekst)}</textarea>
<div class="akcje" style="margin-top:12px">
<button type="button" onclick="navigator.clipboard.writeText(document.getElementById('msg').value).then(()=>this.textContent='Skopiowano ✓')">Kopiuj wiadomość</button>
{mailto}<a class="przycisk drugi" href="/admin">Wróć do listy</a></div>
<details style="margin-top:14px"><summary>Sam link</summary><p class="kod">{e(link)}</p></details></section>""")

    def _strona_hasla(self, admin: str, csrf: str, u: dict, haslo: str, nowe: bool, info: str = "") -> str:
        tekst = self.tekst_hasla(u, haslo)
        temat = f"Dostęp do bazy danych w Claude — {self.cfg.nazwa_konektora}"
        mailto = (f'<a class="przycisk drugi" href="mailto:{quote(u["email"])}?subject={quote(temat)}&body={quote(tekst)}">'
                  f'Otwórz e-mail do {e(u["email"])}</a>' if u.get("email") else "")
        return self._ramka(admin, csrf, f"""<section class="karta szeroka" style="width:100%">
{komunikat(info, "ostr")}<h1>{'Konto utworzone' if nowe else 'Nowe hasło'}: {e(u['imie'])} ({e(u['login'])})</h1>
<p class="sub"><strong>Hasło jest widoczne tylko teraz</strong> — nie da się go później podejrzeć, tylko wygenerować nowe.
Bezpieczniej przekazać je inną drogą niż login (np. login mailem, hasło na Teams/SMS).</p>
<label>Hasło</label><p class="kod" style="font-size:20px;letter-spacing:.06em;margin:4px 0 14px">{e(haslo)}</p>
<label>Wiadomość dla pracownika</label><textarea id="msg" readonly>{e(tekst)}</textarea>
<div class="akcje" style="margin-top:12px">
<button type="button" onclick="navigator.clipboard.writeText(document.getElementById('msg').value).then(()=>this.textContent='Skopiowano ✓')">Kopiuj wiadomość</button>
<button type="button" class="drugi" onclick="navigator.clipboard.writeText('{e(haslo)}').then(()=>this.textContent='Skopiowano ✓')">Kopiuj samo hasło</button>
{mailto}<a class="przycisk drugi" href="/admin">Wróć do listy</a></div></section>""")

    def _strona_audytu(self, admin: str, csrf: str, filtr: str) -> str:
        wpisy = self._czytaj_audyt(filtr.lower(), 300)
        wiersze = []
        for w in wpisy:
            p = w.get("parametry") or {}
            opis = p.get("cel") or ""
            sql = p.get("sql") or ""
            inne = {k: v for k, v in p.items() if k not in ("sql", "cel") and v not in (None, "", [])}
            szczeg = (f'<details><summary>SQL</summary><pre class="kod" style="white-space:pre-wrap">{e(sql)}</pre></details>'
                      if sql else "")
            wynik = (f'<span class="znak ok">ok</span> <span class="cichy">{w.get("wiersze") if w.get("wiersze") is not None else ""}</span>'
                     if w.get("ok") else f'<span class="znak zly">błąd</span><div class="cichy">{e(str(w.get("blad", ""))[:200])}</div>')
            wiersze.append(f"""<tr><td class="cichy">{e(w.get('ts', ''))}</td>
<td><a href="/admin/audyt?login={quote(w.get('login', ''))}">{e(w.get('login', ''))}</a><div class="cichy">{e(w.get('rola', ''))}</div></td>
<td>{e(w.get('narzedzie', ''))}</td><td>{e(opis)}{szczeg}<div class="cichy">{e(json.dumps(inne, ensure_ascii=False)[:160]) if inne else ''}</div></td>
<td>{wynik}</td><td class="cichy">{w.get('czas_s', '')} s</td></tr>""")
        tabela = "".join(wiersze) or '<tr><td colspan="6" class="cichy">Brak wpisów.</td></tr>'
        return self._ramka(admin, csrf, f"""<h1>Audyt zapytań{(' · ' + e(filtr)) if filtr else ''}</h1>
<p class="sub">Ostatnie {len(wpisy)} wywołań narzędzi (najnowsze na górze).{' <a href="/admin/audyt">Pokaż wszystkich</a>' if filtr else ''}</p>
<div class="tabela"><table><thead><tr><th>Czas</th><th>Kto</th><th>Narzędzie</th><th>Cel / zapytanie</th><th>Wynik</th>
<th>Czas</th></tr></thead><tbody>{tabela}</tbody></table></div>""")

    def _czytaj_audyt(self, filtr: str, n: int) -> list[dict]:
        if not self.audyt_plik.exists():
            return []
        with self.audyt_plik.open("rb") as f:
            f.seek(0, 2)
            rozm = f.tell()
            f.seek(max(0, rozm - 2_000_000))
            linie = f.read().decode("utf-8", "replace").splitlines()
        wynik = []
        for ln in reversed(linie):
            try:
                w = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if filtr and w.get("login", "") != filtr:
                continue
            wynik.append(w)
            if len(wynik) >= n:
                break
        return wynik

    # ---------- strony aktywacji ----------
    def _aktywacja_formularz(self, tok: str, login: str, blad: str) -> str:
        return strona("Ustaw hasło · Firebird SQL MCP", f"""<div class="srodek"><form class="karta" method="post" action="/aktywuj">
<h1>Ustaw hasło</h1><p class="sub">Konto <strong>{e(login)}</strong> · dostęp Claude do bazy danych (tylko odczyt).</p>
{komunikat(blad)}<input type="hidden" name="t" value="{e(tok)}">
<input type="text" name="u" value="{e(login)}" autocomplete="username" hidden>
<label for="h1">Nowe hasło</label><input id="h1" name="haslo" type="password" autocomplete="new-password" minlength="12" required autofocus>
<label for="h2">Powtórz hasło</label><input id="h2" name="haslo2" type="password" autocomplete="new-password" minlength="12" required>
<p class="cichy">Min. 12 znaków, małe i wielkie litery oraz cyfra. Zapisz je w menedżerze haseł.</p>
<button class="pelny" type="submit">Ustaw hasło</button></form></div>""")

    def _aktywacja_blad(self, tekst: str = "") -> str:
        return strona("Link nieważny · Firebird SQL MCP", f"""<div class="srodek"><div class="karta"><h1>Link jest nieważny</h1>
<p class="sub">{e(tekst or "Link wygasł albo został już użyty. Poproś administratora o nowy link.")}</p></div></div>""")

    def _aktywacja_ok(self, login: str) -> str:
        k = e(self.cfg.nazwa_konektora)
        return strona("Gotowe · Firebird SQL MCP", f"""<div class="srodek"><div class="karta"><h1>Hasło ustawione ✓</h1>
<p class="sub">Konto <strong>{e(login)}</strong> jest aktywne. Teraz połącz Claude:</p>
<ol style="padding-left:18px;margin:0 0 8px"><li>Otwórz aplikację <strong>Claude</strong> na komputerze.</li>
<li><strong>Ustawienia → Konektory → „{k}” → Połącz</strong>.</li>
<li>Na stronie logowania serwera wpisz login <strong>{e(login)}</strong> i nowe hasło.</li>
<li>W rozmowie włącz konektor (ikona narzędzi) i zadaj pytanie o dane.</li></ol>
<p class="cichy">Możesz zamknąć tę stronę.</p></div></div>""")
