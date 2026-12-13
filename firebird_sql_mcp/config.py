"""Ładowanie konfiguracji (TOML) i sekretów (osobne pliki, nigdy w repo)."""
from __future__ import annotations

import os
import stat
import sys
import tomllib
from fnmatch import fnmatchcase
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


GLOWNA = "main"  # nazwa bazy z sekcji [baza]; kolejne bazy: [bazy.<nazwa>]


@dataclass
class Rola:
    nazwa: str
    opis: str
    narzedzia: list[str]
    tabele: list[str]
    bazy: list[str] = field(default_factory=lambda: [GLOWNA])

    def ma_narzedzie(self, nazwa: str) -> bool:
        return "*" in self.narzedzia or nazwa in self.narzedzia

    def ma_baze(self, nazwa: str) -> bool:
        return "*" in self.bazy or nazwa in self.bazy


@dataclass
class Zrodlo:
    """Jedna baza (system), opcjonalnie podzielona na pliki roczne (częsty wzorzec w starszych ERP)."""
    nazwa: str
    opis: str
    lata: dict[int, str]
    opisy: Path | None = None


@dataclass
class Config:
    host: str
    port: int
    public_url: str
    allowed_hosts: list[str]
    stan_dir: Path
    auth_tryb: str
    plik_uzytkownikow: Path
    access_ttl: int
    refresh_ttl: int
    rola_bez_auth: str
    db_host: str
    db_port: int
    db_charset: str
    db_user: str
    db_password: str = field(repr=False)
    lata: dict[int, str] = field(default_factory=dict)
    max_wierszy: int = 2000
    domyslnie_wierszy: int = 200
    timeout_s: float = 60
    max_rownoleglych: int = 4
    bezczynnosc_s: float = 60
    katalog_plik: Path | None = None
    zaufane_proxy: str = "127.0.0.1"
    panel_wlaczony: bool = True
    panel_sieci: list[str] = field(default_factory=lambda: ["127.0.0.0/8", "::1/128"])
    nazwa_konektora: str = "Firebird SQL (read-only)"
    znacznik_kopii: str = "-RO"
    zaproszenie_h: int = 72
    okno_serwisowe: str | None = None
    role: dict[str, Rola] = field(default_factory=dict)
    tabele_zabronione: list[str] = field(default_factory=list)
    kolumny_zabronione: list[str] = field(default_factory=list)
    zrodla: dict[str, Zrodlo] = field(default_factory=dict)


def _sciezka(p: str) -> Path:
    path = Path(p).expanduser()
    return path if path.is_absolute() else ROOT / path


def wczytaj_plik_hasla(path: Path) -> tuple[str, str]:
    """Plik KEY=VALUE: FB_USER / FB_PASSWORD (akceptuje też USER/PASSWORD/LOGIN/HASLO)."""
    if not path.exists():
        sys.exit(f"Brak pliku z hasłem do bazy: {path}")
    if path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        print(f"UWAGA: {path} jest czytelny dla innych — zalecane chmod 600", file=sys.stderr)
    vals: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            vals[k.strip().upper().removeprefix("EXPORT ").strip()] = v.strip().strip("'\"")
    user = next((vals[k] for k in ("FB_USER", "USER", "LOGIN", "ISC_USER") if k in vals), None)
    pwd = next((vals[k] for k in ("FB_PASSWORD", "PASSWORD", "HASLO", "ISC_PASSWORD") if k in vals), None)
    if not user or not pwd:
        sys.exit(f"W {path} brakuje FB_USER/FB_PASSWORD")
    return user, pwd


def wczytaj(path: str | os.PathLike | None = None) -> Config:
    path = Path(path or os.environ.get("FIREBIRD_MCP_CONFIG") or ROOT / "config" / "config.toml")
    if not path.exists():
        sys.exit(f"Brak konfiguracji {path} — skopiuj config/config.example.toml")
    c = tomllib.loads(path.read_text(encoding="utf-8"))
    s, a, b, lim, bez = c["serwer"], c["auth"], c["baza"], c.get("limity", {}), c.get("bezpieczenstwo", {})
    user, pwd = wczytaj_plik_hasla(_sciezka(b["plik_hasla"]))
    role = {
        n: Rola(n, r.get("opis", n), list(r.get("narzedzia", [])), [t.upper() for t in r.get("tabele", [])],
                [x.lower() for x in r.get("bazy", [GLOWNA])])
        for n, r in c.get("role", {}).items()
    }
    cfg = Config(
        host=s.get("host", "127.0.0.1"),
        port=int(s.get("port", 8765)),
        public_url=s["public_url"].rstrip("/"),
        allowed_hosts=list(s.get("allowed_hosts", [])),
        stan_dir=_sciezka(s.get("stan_dir", "var")),
        auth_tryb=a.get("tryb", "oauth"),
        plik_uzytkownikow=_sciezka(a.get("plik_uzytkownikow", "config/uzytkownicy.toml")),
        access_ttl=int(a.get("access_token_ttl_s", 28800)),
        refresh_ttl=int(a.get("refresh_token_ttl_s", 2592000)),
        rola_bez_auth=a.get("rola_bez_auth", "full"),
        db_host=b["host"],
        db_port=int(b.get("port", 3050)),
        db_charset=b.get("charset", "UTF8"),
        db_user=user,
        db_password=pwd,
        lata={int(k): v for k, v in b.get("lata", {}).items()},
        max_wierszy=int(lim.get("max_wierszy", 2000)),
        domyslnie_wierszy=int(lim.get("domyslnie_wierszy", 200)),
        timeout_s=float(lim.get("timeout_s", 60)),
        max_rownoleglych=int(lim.get("max_rownoleglych", 4)),
        bezczynnosc_s=float(b.get("bezczynnosc_s", 60)),
        okno_serwisowe=b.get("okno_serwisowe") or None,
        zaufane_proxy=str(s.get("zaufane_proxy", "127.0.0.1")),
        panel_wlaczony=bool(c.get("panel", {}).get("wlaczony", True)),
        panel_sieci=list(c.get("panel", {}).get("sieci", ["127.0.0.0/8", "::1/128"])),
        nazwa_konektora=str(c.get("panel", {}).get("nazwa_konektora", "Firebird SQL (read-only)")),
        znacznik_kopii=str(bez.get("znacznik_kopii", "-RO")),
        zaproszenie_h=int(c.get("panel", {}).get("zaproszenie_waznosc_h", 72)),
        katalog_plik=_sciezka(c["katalog"]["opisy"]) if c.get("katalog", {}).get("opisy") else None,
        role=role,
        tabele_zabronione=_suma(ZAWSZE_ZABRONIONE_TABELE, bez.get("tabele_zabronione", [])),
        kolumny_zabronione=_suma(ZAWSZE_ZABRONIONE_KOLUMNY, bez.get("kolumny_zabronione", [])),
    )
    cfg.zrodla[GLOWNA] = Zrodlo(GLOWNA, str(b.get("opis", "Main database")), cfg.lata, cfg.katalog_plik)
    for nazwa, z in c.get("bazy", {}).items():
        nazwa = nazwa.lower()
        if nazwa == GLOWNA or not nazwa.isidentifier():
            sys.exit(f"Konfiguracja: nieprawidłowa nazwa bazy [bazy.{nazwa}]")
        cfg.zrodla[nazwa] = Zrodlo(nazwa, str(z.get("opis", nazwa)), {int(k): v for k, v in z.get("lata", {}).items()},
                                   _sciezka(z["opisy"]) if z.get("opisy") else None)
    if os.environ.get("FIREBIRD_MCP_PUBLIC_URL"):
        cfg.public_url = os.environ["FIREBIRD_MCP_PUBLIC_URL"].rstrip("/")
    if not cfg.lata:
        sys.exit("Konfiguracja: brak [baza.lata]")
    for z in cfg.zrodla.values():
        if not z.lata:
            sys.exit(f"Konfiguracja: baza {z.nazwa} nie ma żadnego roku ([bazy.{z.nazwa}.lata])")
        for rok, plik in z.lata.items():
            # Bezpiecznik: serwer łączy się tylko z plikami oznaczonymi jako kopia (replika), nigdy z produkcją.
            if cfg.znacznik_kopii and cfg.znacznik_kopii not in plik:
                sys.exit(f"Odmowa: plik bazy {z.nazwa} {rok} ({plik}) nie zawiera znacznika kopii "
                         f"'{cfg.znacznik_kopii}'. Nie łączymy się z produkcją.")
    for r in role.values():
        nieznane = [b for b in r.bazy if b != "*" and b not in cfg.zrodla]
        if nieznane:
            sys.exit(f"Rola {r.nazwa}: nieznane bazy {nieznane} (dostępne: {sorted(cfg.zrodla)})")
    if cfg.auth_tryb not in ("oauth", "brak"):
        sys.exit("auth.tryb musi być 'oauth' albo 'brak'")
    if cfg.rola_bez_auth not in role:
        sys.exit(f"auth.rola_bez_auth={cfg.rola_bez_auth} nie istnieje w [role]")
    cfg.stan_dir.mkdir(parents=True, exist_ok=True)
    return cfg


# Minimum zaszyte w kodzie (suma z konfiguracją) — stara konfiguracja na serwerze nie otworzy sekretów.
# Katalogi systemowe Firebirda (metadane, monitoring) — tabele z sekretami konkretnej bazy dopisz w konfiguracji.
ZAWSZE_ZABRONIONE_TABELE = ["RDB$*", "MON$*", "SRV$*"]
ZAWSZE_ZABRONIONE_KOLUMNY = ["*HASLO*", "*PASS*", "*TOKEN*", "*SECRET*", "PIN", "ENCRYPTION*"]


def _suma(stale: list[str], z_pliku: list[str]) -> list[str]:
    return list(dict.fromkeys([x.upper() for x in [*stale, *z_pliku]]))


def pasuje(nazwa: str, wzorce: list[str]) -> bool:
    """Dopasowanie nazwy (tabeli, kolumny) do listy nazw/wzorców z '*' (np. 'SALES_*', '*PASS*')."""
    n = nazwa.upper()
    return any(w == "*" or w == n or ("*" in w and fnmatchcase(n, w)) for w in wzorce)
