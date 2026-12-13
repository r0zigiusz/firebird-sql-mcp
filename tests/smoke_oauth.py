"""Test przepływu OAuth tak, jak robi to konektor claude.ai: discovery → DCR → authorize → login → token → MCP.

  .venv/bin/python tests/smoke_oauth.py http://127.0.0.1:8767 LOGIN HASLO
"""
import asyncio
import base64
import hashlib
import json
import secrets
import sys
from urllib.parse import parse_qs, urlparse

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

CB = "http://localhost:53682/callback"


def dane(r):
    if r.structured_content is not None:
        return r.structured_content
    return json.loads(r.content[0].text)


def ok(cond, msg):
    print(("  OK   " if cond else "  BŁĄD ") + msg)
    if not cond:
        sys.exit(1)


async def main(base: str, login: str, haslo: str):
    async with httpx2.AsyncClient(timeout=60, follow_redirects=False) as h:
        r = await h.post(f"{base}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                         headers={"Accept": "application/json, text/event-stream"})
        ok(r.status_code == 401 and "resource_metadata" in r.headers.get("www-authenticate", ""),
           f"bez tokenu → 401 + WWW-Authenticate ({r.status_code})")
        prm = (await h.get(f"{base}/.well-known/oauth-protected-resource/mcp")).json()
        ok(prm.get("authorization_servers"), f"protected resource metadata: {prm.get('resource')}")
        asm = (await h.get(f"{base}/.well-known/oauth-authorization-server")).json()
        ok(asm.get("registration_endpoint"), "authorization server metadata z DCR")

        zly = await h.post(asm["registration_endpoint"], json={"redirect_uris": ["https://zly.example/cb"],
                                                                "token_endpoint_auth_method": "none"})
        ok(zly.status_code == 400, f"rejestracja z obcym redirect_uri odrzucona ({zly.status_code})")

        reg = (await h.post(asm["registration_endpoint"], json={
            "redirect_uris": [CB], "token_endpoint_auth_method": "none", "client_name": "test",
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]})).json()
        ok("client_id" in reg, f"DCR client_id={reg.get('client_id', '')[:8]}…")

        ver = secrets.token_urlsafe(48)
        chal = base64.urlsafe_b64encode(hashlib.sha256(ver.encode()).digest()).rstrip(b"=").decode()
        r = await h.get(asm["authorization_endpoint"], params={
            "response_type": "code", "client_id": reg["client_id"], "redirect_uri": CB, "state": "xyz",
            "code_challenge": chal, "code_challenge_method": "S256", "resource": prm["resource"]})
        loc = r.headers.get("location", "")
        ok(r.status_code in (302, 307) and "/login?txn=" in loc, "authorize → strona logowania")
        txn = parse_qs(urlparse(loc).query)["txn"][0]

        r = await h.post(f"{base}/login", data={"txn": txn, "login": login, "haslo": "zle-haslo"})
        ok(r.status_code == 401, "złe hasło → 401")
        r = await h.post(f"{base}/login", data={"txn": txn, "login": login, "haslo": haslo})
        loc = r.headers.get("location", "")
        q = parse_qs(urlparse(loc).query)
        ok(r.status_code == 302 and loc.startswith(CB) and q.get("state") == ["xyz"], "login → redirect z kodem")

        tok = (await h.post(asm["token_endpoint"], data={
            "grant_type": "authorization_code", "code": q["code"][0], "redirect_uri": CB,
            "client_id": reg["client_id"], "code_verifier": ver})).json()
        ok("access_token" in tok and "refresh_token" in tok, f"token wydany (ważny {tok.get('expires_in')} s)")
        r = await h.post(asm["token_endpoint"], data={
            "grant_type": "authorization_code", "code": q["code"][0], "redirect_uri": CB,
            "client_id": reg["client_id"], "code_verifier": ver})
        ok(r.status_code == 400, "ponowne użycie kodu odrzucone")

        ref = (await h.post(asm["token_endpoint"], data={
            "grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": reg["client_id"]})).json()
        ok("access_token" in ref, "refresh token działa (rotacja)")
        r = await h.post(asm["token_endpoint"], data={
            "grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": reg["client_id"]})
        ok(r.status_code == 400, "stary refresh token po rotacji odrzucony")
        access = ref["access_token"]

    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {access}"}, timeout=120) as http:
        async with Client(streamable_http_client(f"{base}/mcp", http_client=http)) as c:
            names = [t.name for t in (await c.list_tools()).tools]
            ok("sales_summary" in names and "run_sql" in names, f"narzędzia roli: {names}")
            r = await c.call_tool("catalog", {})
            d = dane(r)
            ok(not r.is_error and d["role"] == "sales", f"catalog jako {d.get('user')} / {d.get('role')}")
            r = await c.call_tool("run_sql", {"purpose": "test roli", "sql": "select first 1 * from SALARY_HISTORY"})
            ok(r.is_error, "rola sales nie widzi SALARY_HISTORY")
            r = await c.call_tool("run_sql", {"purpose": "test", "sql": "select count(*) from CUSTOMER"})
            ok(not r.is_error, f"zapytanie w roli działa: {dane(r).get('rows')}")
    print("\nPrzepływ OAuth: wszystko OK")


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:4]))
