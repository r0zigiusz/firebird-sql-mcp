"""Zarządzanie kontami MCP z linii poleceń (to samo co panel /admin; konta MCP, nie konta bazy!).

  python -m firebird_sql_mcp.admin lista
  python -m firebird_sql_mcp.admin dodaj jan.kowalski --rola sales --imie "Jan Kowalski" [--email ...] [--admin]
  python -m firebird_sql_mcp.admin zapros jan.kowalski        # link aktywacyjny (pracownik sam ustawia hasło)
  python -m firebird_sql_mcp.admin haslo jan.kowalski [--generuj]
  python -m firebird_sql_mcp.admin rola jan.kowalski hr
  python -m firebird_sql_mcp.admin admin jan.kowalski tak|nie
  python -m firebird_sql_mcp.admin blokuj|odblokuj|usun jan.kowalski
"""
from __future__ import annotations

import argparse
import getpass
import os
import secrets
import sys
import time
from pathlib import Path

from .config import ROOT
from .konta import RepoKont, blad_hasla, generuj_haslo, hash_hasla


def _plik(arg: str | None) -> Path:
    if arg:
        return Path(arg)
    if os.environ.get("FIREBIRD_MCP_USERS"):
        return Path(os.environ["FIREBIRD_MCP_USERS"])
    if os.environ.get("FIREBIRD_MCP_CONFIG"):
        try:
            from . import config
            return config.wczytaj().plik_uzytkownikow
        except SystemExit:
            pass
    return ROOT / "config" / "uzytkownicy.toml"


def _pobierz_haslo(generuj: bool) -> str:
    if generuj:
        h = generuj_haslo()
        print(f"Wygenerowane hasło (pokazywane tylko raz): {h}")
        return h
    h1 = getpass.getpass("Hasło: ")
    h2 = getpass.getpass("Powtórz: ")
    blad = blad_hasla(h1, h2)
    if blad:
        sys.exit(blad)
    return h1


def _zakoncz_sesje(login: str) -> None:
    """Po zmianie hasła/blokadzie: unieważnij sesje Claude i zaproszenia (gdy znamy konfigurację)."""
    try:
        from . import config
        from .stan import Stan
        st = Stan(config.wczytaj().stan_dir / "oauth.sqlite3")
        n = st.wyloguj_wszedzie(login.lower())
        st.zuzyj_zaproszenie(login.lower())
        print(f"Zakończono sesji Claude: {n}.")
    except SystemExit:
        pass


def _zapros(login: str) -> None:
    from . import config
    from .stan import Stan
    cfg = config.wczytaj()
    tok = secrets.token_urlsafe(32)
    Stan(cfg.stan_dir / "oauth.sqlite3").nowe_zaproszenie(tok, login, cfg.zaproszenie_h * 3600, "cli")
    do = time.strftime("%d.%m.%Y %H:%M", time.localtime(time.time() + cfg.zaproszenie_h * 3600))
    print(f"Link aktywacyjny dla {login} (jednorazowy, ważny do {do}):\n{cfg.public_url}/aktywuj?t={tok}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Firebird SQL MCP — konta użytkowników")
    ap.add_argument("--plik", help="plik kont (domyślnie z konfiguracji)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("dodaj"); d.add_argument("login"); d.add_argument("--rola", required=True)
    d.add_argument("--imie", default=""); d.add_argument("--email", default="")
    d.add_argument("--admin", action="store_true", help="dostęp do panelu /admin")
    d.add_argument("--generuj", action="store_true", help="od razu wygeneruj hasło (zamiast linku aktywacyjnego)")
    sub.add_parser("lista")
    z = sub.add_parser("zapros"); z.add_argument("login")
    hp = sub.add_parser("haslo"); hp.add_argument("login"); hp.add_argument("--generuj", action="store_true")
    r = sub.add_parser("rola"); r.add_argument("login"); r.add_argument("rola")
    a = sub.add_parser("admin"); a.add_argument("login"); a.add_argument("tak_nie", choices=["tak", "nie"])
    for c in ("blokuj", "odblokuj", "usun"):
        sub.add_parser(c).add_argument("login")
    args = ap.parse_args()

    repo = RepoKont(_plik(args.plik))
    try:
        if args.cmd == "lista":
            for u in repo.wczytaj():
                stan = "aktywny" if u["aktywny"] else "ZABLOKOWANY"
                if not u["haslo"]:
                    stan += " (bez hasła)"
                print(f'{u["login"]:25s} {u["rola"]:12s} {stan:24s} {"admin " if u["admin"] else "":6s}{u["imie"]}')
            return
        if args.cmd == "dodaj":
            hh = hash_hasla(_pobierz_haslo(True)) if args.generuj else ""
            repo.dodaj(args.login, args.rola, args.imie, args.email, args.admin, hh)
            if not args.generuj:
                _zapros(args.login.lower())
        elif args.cmd == "zapros":
            if repo.pobierz(args.login) is None:
                sys.exit("Nie ma takiego konta.")
            _zapros(args.login.lower())
        elif args.cmd == "haslo":
            repo.zmien(args.login, haslo=hash_hasla(_pobierz_haslo(args.generuj)))
            _zakoncz_sesje(args.login)
        elif args.cmd == "rola":
            repo.zmien(args.login, rola=args.rola)
        elif args.cmd == "admin":
            repo.zmien(args.login, admin=args.tak_nie == "tak")
        elif args.cmd == "blokuj":
            repo.zmien(args.login, aktywny=False)
            _zakoncz_sesje(args.login)
        elif args.cmd == "odblokuj":
            repo.zmien(args.login, aktywny=True)
        elif args.cmd == "usun":
            repo.usun(args.login)
    except ValueError as ex:
        sys.exit(str(ex))
    print(f"Zapisano {repo.plik}. Zmiany działają od następnego żądania — bez restartu.")


if __name__ == "__main__":
    main()
