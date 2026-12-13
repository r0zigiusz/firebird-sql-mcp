"""Test panelu /admin + aktywacji /aktywuj + wpływu na OAuth/MCP. Wymaga działającego serwera (auth=oauth).

  .venv/bin/python tests/smoke_panel.py http://127.0.0.1:8768 ADMIN_LOGIN ADMIN_HASLO
"""
import asyncio
import base64
import hashlib
import json
import re
import secrets
import sys
from html import unescape
from urllib.parse import parse_qs, urlparse

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

CB = "http://localhost:53682/callback"
NOWY = f"jan.test{secrets.randbelow(9999)}"
HASLO = "TestoweHaslo2026x"


def ok(cond, msg):
    print(("  OK   " if cond else "  BŁĄD ") + msg)
    if not cond:
        sys.exit(1)


def csrf_z(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


async def token_oauth(base, login, haslo):
    async with httpx2.AsyncClient(timeout=60, follow_redirects=False) as h:
        asm = (await h.get(f"{base}/.well-known/oauth-authorization-server")).json()
        reg = (await h.post(asm["registration_endpoint"], json={"redirect_uris": [CB], "token_endpoint_auth_method": "none"})).json()
        ver = secrets.token_urlsafe(48)
        chal = base64.urlsafe_b64encode(hashlib.sha256(ver.encode()).digest()).rstrip(b"=").decode()
        r = await h.get(asm["authorization_endpoint"], params={"response_type": "code", "client_id": reg["client_id"],
                        "redirect_uri": CB, "state": "s", "code_challenge": chal, "code_challenge_method": "S256"})
        txn = parse_qs(urlparse(r.headers["location"]).query)["txn"][0]
        r = await h.post(f"{base}/login", data={"txn": txn, "login": login, "haslo": haslo})
        if r.status_code != 302:
            return None, r.status_code
        kod = parse_qs(urlparse(r.headers["location"]).query)["code"][0]
        t = (await h.post(asm["token_endpoint"], data={"grant_type": "authorization_code", "code": kod,
                          "redirect_uri": CB, "client_id": reg["client_id"], "code_verifier": ver})).json()
        return t["access_token"], 200


async def narzedzie(base, token, nazwa, arg):
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=60) as http:
        async with Client(streamable_http_client(f"{base}/mcp", http_client=http)) as c:
            names = [t.name for t in (await c.list_tools()).tools]
            r = await c.call_tool(nazwa, arg)
            return names, r


async def main(base, admin, admin_haslo):
    async with httpx2.AsyncClient(base_url=base, timeout=60, follow_redirects=False) as a:
        r = await a.get("/admin")
        ok(r.status_code == 200 and 'action="/admin/login"' in r.text, "panel bez sesji → formularz logowania")
        r = await a.post("/admin/login", data={"login": admin, "haslo": "zle"})
        ok(r.status_code == 401, "złe hasło admina → 401")
        r = await a.post("/admin/login", data={"login": admin, "haslo": admin_haslo})
        ok(r.status_code == 303 and "fbmcp_admin" in r.headers.get("set-cookie", "") and "HttpOnly" in r.headers["set-cookie"],
           "logowanie admina → ciasteczko HttpOnly")
        r = await a.get("/admin")
        ok("Dodaj pracownika" in r.text, "pulpit po zalogowaniu")
        csrf = csrf_z(r.text)

        r = await a.post("/admin/dodaj", data={"imie": "Jan Testowy", "login": NOWY, "email": "jan@example.com",
                                               "rola": "sales", "csrf": "zly"})
        ok(r.status_code == 400, "POST bez poprawnego CSRF odrzucony")
        r = await a.post("/admin/dodaj", data={"imie": "Jan Testowy", "login": NOWY, "email": "jan@example.com",
                                               "rola": "sales", "csrf": csrf})
        m = re.search(r"(https?://[^\s<]+/aktywuj\?t=[A-Za-z0-9_\-]+)", unescape(r.text))
        ok(r.status_code == 200 and m and "mailto:" in r.text, "dodano pracownika → link aktywacyjny + wiadomość + mailto")
        link = m.group(1).replace(urlparse(m.group(1)).netloc, urlparse(base).netloc)
        tok = parse_qs(urlparse(link).query)["t"][0]

        tkn, st = await token_oauth(base, NOWY, HASLO)
        ok(tkn is None and st == 401, "przed aktywacją nie da się zalogować")

        r = await a.get(f"/aktywuj?t={tok}")
        ok(r.status_code == 200 and "Ustaw hasło" in r.text and "no-referrer" in r.headers.get("referrer-policy", ""),
           "strona aktywacji (Referrer-Policy: no-referrer)")
        r = await a.post("/aktywuj", data={"t": tok, "haslo": "krotkie", "haslo2": "krotkie"})
        ok(r.status_code == 400, "słabe hasło odrzucone")
        r = await a.post("/aktywuj", data={"t": tok, "haslo": HASLO, "haslo2": HASLO})
        ok(r.status_code == 200 and "Hasło ustawione" in r.text, "aktywacja konta")
        r = await a.get(f"/aktywuj?t={tok}")
        ok(r.status_code == 400, "link jednorazowy — drugi raz nieważny")

        tkn, st = await token_oauth(base, NOWY, HASLO)
        ok(tkn is not None, "pracownik loguje się w OAuth (jak w Claude)")
        names, res = await narzedzie(base, tkn, "catalog", {})
        ok(not res.is_error and "sales_summary" in names, f"MCP działa w roli sales ({len(names)} narzędzi)")

        r = await a.post("/admin/akcja", data={"csrf": csrf, "login": NOWY, "akcja": "rola", "rola": "hr"})
        ok(r.status_code == 303, "zmiana roli na hr")
        names, _ = await narzedzie(base, tkn, "list_databases", {})
        ok("sales_summary" not in names, "nowa rola działa od razu (ten sam token, bez sales_summary)")

        r = await a.post("/admin/akcja", data={"csrf": csrf, "login": NOWY, "akcja": "blokuj"})
        ok(r.status_code == 303, "blokada konta")
        try:
            await narzedzie(base, tkn, "list_databases", {})
            ok(False, "zablokowany nadal ma dostęp!")
        except Exception:
            ok(True, "po blokadzie token odrzucony natychmiast")
        await a.post("/admin/akcja", data={"csrf": csrf, "login": NOWY, "akcja": "odblokuj"})

        r = await a.post("/admin/akcja", data={"csrf": csrf, "login": NOWY, "akcja": "reset"})
        ok(r.status_code == 200 and "/aktywuj?t=" in r.text, "reset dostępu → nowy link")
        tkn2, st = await token_oauth(base, NOWY, HASLO)
        ok(tkn2 is None, "po resecie stare hasło nie działa")

        # --- wariant: administrator generuje hasło ---
        drugi = NOWY + "h"
        r = await a.post("/admin/dodaj", data={"imie": "Hanna Hasło", "login": drugi, "rola": "sales",
                                               "sposob": "haslo", "csrf": csrf})
        m = re.search(r'letter-spacing:\.06em[^>]*>([A-Za-z0-9]+)</p>', r.text)
        ok(r.status_code == 200 and m and "widoczne tylko teraz" in r.text, "dodanie z wygenerowanym hasłem")
        h1 = m.group(1)
        tkn, st = await token_oauth(base, drugi, h1)
        ok(tkn is not None, "logowanie wygenerowanym hasłem (bez linku)")
        r = await a.post("/admin/akcja", data={"csrf": csrf, "login": drugi, "akcja": "haslo"})
        h2 = re.search(r'letter-spacing:\.06em[^>]*>([A-Za-z0-9]+)</p>', r.text).group(1)
        ok(h2 != h1, "„Ustaw nowe hasło” → nowe hasło")
        ok((await token_oauth(base, drugi, h1))[0] is None, "stare hasło przestało działać")
        ok((await token_oauth(base, drugi, h2))[0] is not None, "nowe hasło działa")
        await a.post("/admin/akcja", data={"csrf": csrf, "login": drugi, "akcja": "usun"})

        r = await a.get(f"/admin/audyt?login={NOWY}")
        ok(r.status_code == 200 and "catalog" in r.text, "audyt pokazuje zapytania pracownika")
        r = await a.post("/admin/akcja", data={"csrf": csrf, "login": admin, "akcja": "usun"})
        ok("Nie%C5%BC" in r.headers.get("location", "") or "Nie" in r.headers.get("location", ""),
           "admin nie może usunąć sam siebie")
        r = await a.post("/admin/akcja", data={"csrf": csrf, "login": NOWY, "akcja": "usun"})
        ok(r.status_code == 303, "usunięcie konta testowego")
        r = await a.get("/admin")
        ok(NOWY not in r.text, "konto zniknęło z listy")
        r = await a.post("/admin/wyloguj", data={"csrf": csrf})
        r = await a.get("/admin")
        ok('action="/admin/login"' in r.text, "wylogowanie z panelu")
    print("\nPanel: wszystko OK")


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:4]))
