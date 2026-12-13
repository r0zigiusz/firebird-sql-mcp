"""Start serwera: python -m firebird_sql_mcp [--config ścieżka]"""
from __future__ import annotations

import argparse
import logging

import uvicorn

from . import config as config_mod
from .server import transport_security, zbuduj


def main() -> None:
    ap = argparse.ArgumentParser(description="Firebird SQL MCP server (read-only)")
    ap.add_argument("--config", help="plik konfiguracji TOML (domyślnie config/config.toml)")
    ap.add_argument("--stdio", action="store_true", help="transport stdio (lokalnie, np. Claude Desktop) zamiast HTTP")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    cfg = config_mod.wczytaj(args.config)
    if args.stdio:
        cfg.auth_tryb = "brak"
    mcp, bazy = zbuduj(cfg)
    if args.stdio:
        mcp.run("stdio")
        return
    app = mcp.streamable_http_app(streamable_http_path="/mcp", stateless_http=True,
                                  transport_security=transport_security(cfg), host=cfg.host)
    logging.getLogger("firebird_sql_mcp").info("Firebird SQL MCP: %s/mcp (auth=%s, databases=%s)", cfg.public_url, cfg.auth_tryb,
                                         {n: sorted(z.lata) for n, z in cfg.zrodla.items()})
    try:
        uvicorn.run(app, host=cfg.host, port=cfg.port, proxy_headers=True, forwarded_allow_ips=cfg.zaufane_proxy,
                    log_level="info")
    finally:
        bazy.zamknij()


if __name__ == "__main__":
    main()
