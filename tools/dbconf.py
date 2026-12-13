"""Wczytanie danych dostępowych do bazy z ~/.firebird-mcp-db (nigdy z czatu/repo) — dla narzędzi w tools/.

Obsługiwany format pliku (KEY=VALUE, komentarze '#'):
    FB_USER=...
    FB_PASSWORD=...
    # opcjonalnie:
    FB_HOST=127.0.0.1
    FB_PORT=3050
    FB_DATABASE=/var/lib/firebird/data/employee-RO.fdb
    FB_CHARSET=UTF8
Akceptowane są też klucze USER/LOGIN i PASSWORD/HASLO albo dwie gołe linie: login, hasło.
"""
from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

CONF_PATH = Path(os.environ.get("FIREBIRD_MCP_DB_CONF", "~/.firebird-mcp-db")).expanduser()

DEFAULTS = {
    "host": "127.0.0.1",
    "port": "3050",
    "database": "/var/lib/firebird/data/employee-RO.fdb",
    "charset": "UTF8",
}

ALIASES = {
    "user": {"FB_USER", "USER", "LOGIN", "ISC_USER"},
    "password": {"FB_PASSWORD", "PASSWORD", "HASLO", "PASS", "ISC_PASSWORD"},
    "host": {"FB_HOST", "HOST"},
    "port": {"FB_PORT", "PORT"},
    "database": {"FB_DATABASE", "DATABASE", "DB"},
    "charset": {"FB_CHARSET", "CHARSET"},
}


def load() -> dict:
    if not CONF_PATH.exists():
        sys.exit(f"Brak pliku {CONF_PATH} — utwórz go (patrz docstring tools/dbconf.py).")
    mode = CONF_PATH.stat().st_mode
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        print(f"UWAGA: {CONF_PATH} jest czytelny dla innych — zalecane: chmod 600 {CONF_PATH}",
              file=sys.stderr)

    cfg = dict(DEFAULTS)
    bare: list[str] = []
    for raw in CONF_PATH.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            k = k.strip().upper().removeprefix("EXPORT ").strip()
            v = v.strip().strip('"').strip("'")
            for name, keys in ALIASES.items():
                if k in keys:
                    cfg[name] = v
        else:
            bare.append(line)
    if "user" not in cfg and len(bare) >= 2:
        cfg["user"], cfg["password"] = bare[0], bare[1]
    missing = [k for k in ("user", "password") if not cfg.get(k)]
    if missing:
        sys.exit(f"W {CONF_PATH} brakuje: {', '.join(missing)}")
    cfg["port"] = int(cfg["port"])
    return cfg


def connect(cfg: dict | None = None):
    import firebirdsql

    cfg = cfg or load()
    return firebirdsql.connect(
        host=cfg["host"],
        port=cfg["port"],
        database=cfg["database"],
        user=cfg["user"],
        password=cfg["password"],
        charset=cfg["charset"],
    )
