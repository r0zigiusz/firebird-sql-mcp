"""Wbudowany serwer autoryzacji OAuth 2.1 (DCR + PKCE) z prostą stroną logowania.

Konektory claude.ai wymagają OAuth. Pracownik loguje się kontem MCP (login + hasło), nie hasłem do bazy.
Rola wynika z konta i jest sprawdzana przy KAŻDYM żądaniu (zmiana roli/blokada działa od razu).
Stronę logowania można zastąpić zewnętrznym SSO (Entra ID / Google) — reszta zostaje bez zmian.
"""
from __future__ import annotations

import secrets
import threading
import time
import tomllib
from dataclasses import dataclass
from urllib.parse import urlsplit
from html import escape as e
from pathlib import Path

from mcp.server.auth.provider import (
    AccessToken, AuthorizationCode, AuthorizationParams, RefreshToken, RegistrationError, TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from .config import Config
from .konta import hash_hasla, sprawdz_haslo  # noqa: F401  (hash_hasla re-eksport dla zgodności)
from .stan import Stan, h
from .wyglad import komunikat, strona

SCOPE = "db.read"
DOZWOLONE_REDIRECT = {
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
}
LOKALNE_HOSTY = {"localhost", "127.0.0.1"}  # Claude Code / MCP Inspector: kod trafia na komputer pracownika


def redirect_dozwolony(uri: str) -> bool:
    """Dokładne dopasowanie (nie fnmatch: 'http://localhost:1@evil.example/cb' ma hosta evil.example)."""
    if uri in DOZWOLONE_REDIRECT:
        return True
    try:
        u = urlsplit(uri)
        port = u.port
    except ValueError:
        return False
    return (u.scheme == "http" and "@" not in u.netloc and u.hostname in LOKALNE_HOSTY
            and port is not None and not u.query and not u.fragment)


# ---------------- Użytkownicy (odczyt z cache po mtime) ----------------
@dataclass
class Uzytkownik:
    login: str
    imie: str
    rola: str
    haslo: str
    aktywny: bool = True
    admin: bool = False
    email: str = ""


class Uzytkownicy:
    """Plik TOML przeładowywany przy zmianie (mtime) — bez restartu serwera."""

    def __init__(self, plik: Path):
        self.plik = plik
        self._mtime = -1.0
        self._dane: dict[str, Uzytkownik] = {}
        self._lock = threading.Lock()

    def _odswiez(self):
        mt = self.plik.stat().st_mtime_ns if self.plik.exists() else 0
        if mt != self._mtime:
            dane = tomllib.loads(self.plik.read_text(encoding="utf-8")) if self.plik.exists() else {}
            self._dane = {
                u["login"].lower(): Uzytkownik(u["login"].lower(), u.get("imie", u["login"]), u["rola"],
                                               u.get("haslo", ""), bool(u.get("aktywny", True)),
                                               bool(u.get("admin", False)), u.get("email", ""))
                for u in dane.get("uzytkownik", [])}
            self._mtime = mt

    def pobierz(self, login: str) -> Uzytkownik | None:
        """Tylko konta aktywne (zablokowane → None)."""
        with self._lock:
            self._odswiez()
            u = self._dane.get(login.lower())
            return u if u and u.aktywny else None

    def wszyscy(self) -> list[Uzytkownik]:
        with self._lock:
            self._odswiez()
            return list(self._dane.values())


class LimitProb:
    """Prosty limit nieudanych prób (logowanie MCP, logowanie do panelu)."""

    def __init__(self, max_prob: int = 8, okno_s: int = 900):
        self.max, self.okno = max_prob, okno_s
        self._p: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def zablokowany(self, *klucze: str) -> bool:
        t = time.time()
        with self._lock:
            for k in klucze:
                self._p[k] = [x for x in self._p.get(k, []) if t - x < self.okno]
            return any(len(self._p[k]) >= self.max for k in klucze)

    def porazka(self, *klucze: str) -> None:
        with self._lock:
            for k in klucze:
                self._p.setdefault(k, []).append(time.time())


# ---------------- Provider OAuth ----------------
class OAuthProvider:
    def __init__(self, cfg: Config, uzytkownicy: Uzytkownicy, stan: Stan):
        self.cfg = cfg
        self.uz = uzytkownicy
        self.s = stan
        self.limit = LimitProb()

    # --- rejestracja klienta (DCR) ---
    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        r = self.s.ex("select dane from klienci where client_id=?", client_id)
        return OAuthClientInformationFull.model_validate_json(r[0][0]) if r else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        for uri in client_info.redirect_uris or []:
            if not redirect_dozwolony(str(uri)):
                raise RegistrationError(error="invalid_redirect_uri",
                                        error_description=f"Niedozwolony redirect_uri: {uri}")
        self.s.ex("insert or replace into klienci values(?,?,?)", client_info.client_id,
                  client_info.model_dump_json(), time.time())

    # --- autoryzacja: przekierowanie na stronę logowania ---
    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        txn = secrets.token_urlsafe(24)
        self.s.ex("insert into transakcje values(?,?,?,?)", txn, client.client_id, params.model_dump_json(),
                  time.time() + 600)
        return f"{self.cfg.public_url}/login?txn={txn}"

    async def strona_logowania(self, request: Request) -> Response:
        txn = request.query_params.get("txn") or ""
        if request.method == "GET":
            return HTMLResponse(_formularz(txn, ""))
        form = await request.form()
        txn = str(form.get("txn", ""))
        login = str(form.get("login", "")).strip().lower()
        haslo = str(form.get("haslo", ""))
        ip = request.client.host if request.client else "?"
        r = self.s.ex("select client_id, params, wygasa from transakcje where txn=?", txn)
        if not r or r[0][2] < time.time():
            return HTMLResponse(_formularz("", "Sesja logowania wygasła — wróć do Claude i połącz ponownie."), 400)
        if self.limit.zablokowany(ip, login):
            return HTMLResponse(_formularz(txn, "Zbyt wiele nieudanych prób. Spróbuj za 15 minut."), 429)
        u = self.uz.pobierz(login)
        if not u or not sprawdz_haslo(haslo, u.haslo):
            self.limit.porazka(ip, login)
            return HTMLResponse(_formularz(txn, "Nieprawidłowy login lub hasło."), 401)
        client_id, params_json, _ = r[0]
        self.s.ex("delete from transakcje where txn=?", txn)
        self.s.odnotuj_logowanie(u.login)
        params = AuthorizationParams.model_validate_json(params_json)
        kod = secrets.token_urlsafe(32)
        ac = AuthorizationCode(code=kod, scopes=[SCOPE], expires_at=time.time() + 300, client_id=client_id,
                               code_challenge=params.code_challenge, redirect_uri=params.redirect_uri,
                               redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
                               resource=params.resource, subject=u.login)
        self.s.ex("insert into kody values(?,?,?)", kod, ac.model_dump_json(), ac.expires_at)
        return RedirectResponse(construct_redirect_uri(str(params.redirect_uri), code=kod, state=params.state),
                                status_code=302)

    # --- kody i tokeny ---
    async def load_authorization_code(self, client, authorization_code: str) -> AuthorizationCode | None:
        r = self.s.ex("select dane from kody where kod=?", authorization_code)
        if not r:
            return None
        ac = AuthorizationCode.model_validate_json(r[0][0])
        return ac if ac.client_id == client.client_id and ac.expires_at > time.time() else None

    def _wydaj(self, client_id: str, login: str, scopes: list[str], resource: str | None) -> OAuthToken:
        acc, ref = secrets.token_urlsafe(32), secrets.token_urlsafe(40)
        teraz = int(time.time())
        self.s.ex("insert into tokeny values(?,?,?,?,?,?,?,?)", h(acc), "access", client_id, login,
                  " ".join(scopes), teraz + self.cfg.access_ttl, resource, h(ref))
        self.s.ex("insert into tokeny values(?,?,?,?,?,?,?,?)", h(ref), "refresh", client_id, login,
                  " ".join(scopes), teraz + self.cfg.refresh_ttl, resource, h(acc))
        return OAuthToken(access_token=acc, expires_in=self.cfg.access_ttl, scope=" ".join(scopes),
                          refresh_token=ref)

    async def exchange_authorization_code(self, client, authorization_code: AuthorizationCode) -> OAuthToken:
        self.s.ex("delete from kody where kod=?", authorization_code.code)  # jednorazowy
        if not authorization_code.subject or not self.uz.pobierz(authorization_code.subject):
            raise TokenError(error="invalid_grant", error_description="Konto nieaktywne")
        return self._wydaj(client.client_id, authorization_code.subject, authorization_code.scopes,
                           authorization_code.resource)

    async def load_refresh_token(self, client, refresh_token: str) -> RefreshToken | None:
        r = self.s.ex("select client_id, login, scopes, wygasa, resource from tokeny where hash=? and rodzaj='refresh'",
                      h(refresh_token))
        if not r or r[0][0] != client.client_id or r[0][3] < time.time():
            return None
        return RefreshToken(token=refresh_token, client_id=r[0][0], scopes=r[0][2].split(), expires_at=r[0][3],
                            resource=r[0][4], subject=r[0][1])

    async def exchange_refresh_token(self, client, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        if not refresh_token.subject or not self.uz.pobierz(refresh_token.subject):
            raise TokenError(error="invalid_grant", error_description="Konto nieaktywne")
        hh = h(refresh_token.token)
        para = self.s.ex("select para from tokeny where hash=?", hh)
        self.s.ex("delete from tokeny where hash=?", hh)  # rotacja refresh tokenu
        if para:
            self.s.ex("delete from tokeny where hash=?", para[0][0])
        return self._wydaj(client.client_id, refresh_token.subject, scopes or refresh_token.scopes,
                           refresh_token.resource)

    async def load_access_token(self, token: str) -> AccessToken | None:
        r = self.s.ex("select client_id, login, scopes, wygasa, resource from tokeny where hash=? and rodzaj='access'",
                      h(token))
        if not r or r[0][3] < time.time():
            return None
        u = self.uz.pobierz(r[0][1])
        if not u or u.rola not in self.cfg.role:
            return None
        return AccessToken(token=token, client_id=r[0][0], scopes=r[0][2].split(), expires_at=r[0][3],
                           resource=r[0][4], subject=u.login, claims={"rola": u.rola, "imie": u.imie})

    async def revoke_token(self, token) -> None:
        hh = h(token.token)
        para = self.s.ex("select para from tokeny where hash=?", hh)
        self.s.ex("delete from tokeny where hash=?", hh)
        if para:
            self.s.ex("delete from tokeny where hash=?", para[0][0])

    async def exchange_identity_assertion(self, client, params):
        raise TokenError(error="unsupported_grant_type", error_description="Nieobsługiwane")

    def sprzataj(self):
        self.s.sprzataj()


def _formularz(txn: str, blad: str) -> str:
    return strona("Logowanie · Firebird SQL MCP", f"""<div class="srodek"><form class="karta" method="post" action="/login">
<h1>Firebird SQL MCP</h1>
<p class="sub">Zaloguj się, aby połączyć Claude z bazą danych (tylko odczyt).</p>{komunikat(blad)}
<input type="hidden" name="txn" value="{e(txn)}">
<label for="l">Login</label><input id="l" name="login" autocomplete="username" autocapitalize="none" required autofocus>
<label for="h">Hasło</label><input id="h" name="haslo" type="password" autocomplete="current-password" required>
<button class="pelny" type="submit">Zaloguj i połącz</button>
<p class="cichy" style="margin-top:14px">Nie masz hasła? Użyj linku aktywacyjnego, który dostałeś od administratora.</p>
</form></div>""")
