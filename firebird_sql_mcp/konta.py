"""Konta pracowników MCP (plik TOML) — odczyt i bezpieczny zapis (panel + CLI).

Pola konta: login, imie, email, rola, haslo (hash scrypt; "" = konto czeka na aktywację), aktywny, admin, utworzono.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import threading
import time
import tomllib
from pathlib import Path

RE_LOGIN = re.compile(r"^[a-z0-9][a-z0-9._-]{1,39}$")
MIN_HASLO = 12


def hash_hasla(haslo: str) -> str:
    salt = secrets.token_bytes(16)
    n, r, p = 2 ** 14, 8, 1
    h = hashlib.scrypt(haslo.encode(), salt=salt, n=n, r=r, p=p, dklen=32)
    return f"scrypt${n}${r}${p}${base64.b64encode(salt).decode()}${base64.b64encode(h).decode()}"


def sprawdz_haslo(haslo: str, zapis: str) -> bool:
    if not zapis or not haslo:
        return False
    try:
        _, n, r, p, salt, h = zapis.split("$")
        calc = hashlib.scrypt(haslo.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(calc, base64.b64decode(h))
    except Exception:
        return False


_ZNAKI_MALE = "abcdefghijkmnopqrstuvwxyz"     # bez l
_ZNAKI_DUZE = "ABCDEFGHJKLMNPQRSTUVWXYZ"      # bez I, O
_CYFRY = "23456789"                           # bez 0, 1


def generuj_haslo(dlugosc: int = 16) -> str:
    """Losowe hasło do przepisania: bez mylących znaków, zawsze małe + wielkie litery + cyfry."""
    wszystkie = _ZNAKI_MALE + _ZNAKI_DUZE + _CYFRY
    while True:
        h = "".join(secrets.choice(wszystkie) for _ in range(dlugosc))
        if (any(c in _ZNAKI_MALE for c in h) and any(c in _ZNAKI_DUZE for c in h)
                and sum(c in _CYFRY for c in h) >= 2):
            return h


def blad_hasla(haslo: str, powtorz: str | None = None) -> str | None:
    if powtorz is not None and haslo != powtorz:
        return "Hasła się różnią."
    if len(haslo) < MIN_HASLO:
        return f"Hasło musi mieć co najmniej {MIN_HASLO} znaków."
    if haslo.lower() == haslo or haslo.upper() == haslo or not re.search(r"\d", haslo):
        return "Hasło musi zawierać małe i wielkie litery oraz cyfrę."
    return None


def _esc(s: str) -> str:
    return str(s).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


class RepoKont:
    """Jedno źródło prawdy dla zapisu pliku kont. Zapis atomowy (tmp + replace), zachowuje właściciela pliku."""

    _lock = threading.Lock()

    def __init__(self, plik: Path):
        self.plik = Path(plik)

    def wczytaj(self) -> list[dict]:
        if not self.plik.exists():
            return []
        lista = tomllib.loads(self.plik.read_text(encoding="utf-8")).get("uzytkownik", [])
        for u in lista:
            u["login"] = u["login"].lower()
            u.setdefault("imie", u["login"])
            u.setdefault("email", "")
            u.setdefault("haslo", "")
            u.setdefault("aktywny", True)
            u.setdefault("admin", False)
            u.setdefault("utworzono", "")
        return lista

    def _zapisz(self, lista: list[dict]) -> None:
        out = ["# Konta serwera MCP — zarządzane przez panel /admin lub `python -m firebird_sql_mcp.admin`.",
               "# Hasła jako hash scrypt; haslo = \"\" oznacza konto czekające na aktywację.", ""]
        for u in sorted(lista, key=lambda x: x["login"]):
            out += ["[[uzytkownik]]",
                    f'login = "{_esc(u["login"])}"',
                    f'imie = "{_esc(u.get("imie", u["login"]))}"',
                    f'email = "{_esc(u.get("email", ""))}"',
                    f'rola = "{_esc(u["rola"])}"',
                    f'haslo = "{_esc(u.get("haslo", ""))}"',
                    f'aktywny = {"true" if u.get("aktywny", True) else "false"}',
                    f'admin = {"true" if u.get("admin", False) else "false"}',
                    f'utworzono = "{_esc(u.get("utworzono", ""))}"', ""]
        tmp = self.plik.with_name(self.plik.name + f".tmp{os.getpid()}")
        tmp.write_text("\n".join(out), encoding="utf-8")
        os.chmod(tmp, 0o600)
        if self.plik.exists() and hasattr(os, "chown"):
            st = self.plik.stat()
            try:
                os.chown(tmp, st.st_uid, st.st_gid)
            except PermissionError:
                pass
        tmp.replace(self.plik)

    def pobierz(self, login: str) -> dict | None:
        return next((u for u in self.wczytaj() if u["login"] == login.lower()), None)

    def dodaj(self, login: str, rola: str, imie: str = "", email: str = "", admin: bool = False,
              haslo_hash: str = "") -> dict:
        login = login.strip().lower()
        if not RE_LOGIN.match(login):
            raise ValueError("Login: 2–40 znaków, małe litery, cyfry, kropka, myślnik, podkreślnik.")
        with self._lock:
            lista = self.wczytaj()
            if any(u["login"] == login for u in lista):
                raise ValueError(f"Login {login} już istnieje.")
            u = {"login": login, "imie": imie.strip() or login, "email": email.strip(), "rola": rola,
                 "haslo": haslo_hash, "aktywny": True, "admin": bool(admin),
                 "utworzono": time.strftime("%Y-%m-%d %H:%M")}
            lista.append(u)
            self._zapisz(lista)
            return u

    def zmien(self, login: str, **pola) -> dict:
        with self._lock:
            lista = self.wczytaj()
            u = next((x for x in lista if x["login"] == login.lower()), None)
            if u is None:
                raise ValueError(f"Nie ma konta {login}.")
            u.update(pola)
            self._zapisz(lista)
            return u

    def usun(self, login: str) -> None:
        with self._lock:
            lista = self.wczytaj()
            nowa = [u for u in lista if u["login"] != login.lower()]
            if len(nowa) == len(lista):
                raise ValueError(f"Nie ma konta {login}.")
            self._zapisz(nowa)
