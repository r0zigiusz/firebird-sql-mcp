"""Generuje deploy/firebird/grants.sql: GRANT SELECT dla użytkownika MCP na wszystkie tabele/widoki
poza zabronionymi w konfiguracji (hasła, tokeny). Źródło: schema/schema.json (tools/dump_schema.py).

  .venv/bin/python tools/generate_grants.py [--user MCP_READER] [--config config/config.toml]
"""
from __future__ import annotations

import argparse
import json
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from firebird_sql_mcp.config import pasuje  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--user", default="MCP_READER")
    ap.add_argument("--config", default=str(ROOT / "config" / "config.example.toml"))
    a = ap.parse_args()
    cfg = tomllib.loads(Path(a.config).read_text(encoding="utf-8"))
    zabronione = [t.upper() for t in cfg.get("bezpieczenstwo", {}).get("tabele_zabronione", [])]
    rel = json.loads((ROOT / "schema" / "schema.json").read_text(encoding="utf-8"))["relations"]
    ok = sorted(n for n in rel if not pasuje(n, zabronione))
    pominiete = sorted(n for n in rel if pasuje(n, zabronione))
    out = [f"-- GRANT SELECT dla {a.user} — wygenerowane przez tools/generate_grants.py",
           f"-- {len(ok)} relacji; pominięte (wrażliwe): {', '.join(pominiete)}",
           "-- Uruchom na KAŻDEJ kopii po odtworzeniu, PRZED gfix -mode read_only.", "SET AUTODDL ON;"]
    out += [f"GRANT SELECT ON {n} TO {a.user};" for n in ok]
    out += ["COMMIT;", ""]
    dst = ROOT / "deploy" / "firebird" / "grants.sql"
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text("\n".join(out), encoding="utf-8")
    print(f"{dst}: {len(ok)} GRANT, pominięte: {pominiete}")


if __name__ == "__main__":
    main()
