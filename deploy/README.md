# Deployment

Two variants. Both put the server behind a reverse proxy and expose it at `https://mcp.example.com`
(replace with your domain). The MCP process itself always listens on `127.0.0.1:8765`.

## Access model (both variants)

| Path | Who may reach it |
|---|---|
| `/mcp`, `/token`, `/register`, `/revoke` | only the MCP client's backend (for claude.ai: Anthropic's published egress ranges, see `geo` block in the nginx config) |
| `/authorize`, `/login`, `/aktywuj` | the user's browser (any IP), rate-limited |
| `/.well-known/*` | public (OAuth metadata) |
| `/admin` | **never** from the internet — LAN or SSH tunnel only (also enforced in the app by `[panel].sieci`) |
| `/health` | localhost only (monitoring) |

Check Anthropic's current IP ranges before deploying: <https://platform.claude.com/docs/en/api/ip-addresses>.

## Database side (do this first)

1. Work on a **replica**, never on production. Restore a backup to a file whose name contains the replica marker
   (default `-RO`, e.g. `employee-RO.fdb`); the server refuses any other file.
2. Create a dedicated user with `SELECT` only:
   `gsec -user SYSDBA -password … -add MCP_READER -pw '<strong password>'`
3. Generate grants from the live schema and apply them, then switch the replica to read-only:
   ```bash
   .venv/bin/python tools/dump_schema.py                 # → schema/schema.json (gitignored)
   .venv/bin/python tools/generate_grants.py --config config/config.toml   # → deploy/firebird/grants.sql
   SYSDBA_PASS=… deploy/firebird/prepare_replica.sh /var/lib/firebird/data/employee-RO.fdb
   ```
   Grants live inside the database file, so re-run `prepare_replica.sh` after every restore.
4. If the replica is restored on a schedule, set `[baza].okno_serwisowe` — the server closes idle connections and
   refuses queries in that window so the restore is not blocked.

## Variant A — Docker Compose

```bash
DOMENA=mcp.example.com ./deploy/docker/prepare.sh   # creates ./dane (config, state) and .env; never overwrites
nano dane/config/db.env                             # MCP_READER login/password
docker compose --profile nginx up -d --build        # nginx + Let's Encrypt (ports 80/443 forwarded here)
./deploy/docker/certificate.sh                      # first certificate (self-signed bootstrap → certbot)
# or, without opening ports:
# CLOUDFLARE_TUNNEL_TOKEN=… in .env, then: docker compose --profile cloudflare up -d --build
docker compose exec firebird-sql-mcp python -m firebird_sql_mcp.admin dodaj alice --rola sales --admin --generuj
```

The container runs read-only, without capabilities, as an unprivileged user; state (OAuth tokens in SQLite and
the audit log) lives in `./dane/stan`.

## Variant B — systemd + nginx on Debian/Ubuntu

```bash
sudo DOMENA=mcp.example.com CERTBOT_EMAIL=admin@example.com ./deploy/install.sh
```

Idempotent: installs into `/opt/firebird-sql-mcp`, config in `/etc/firebird-sql-mcp`, state in
`/var/lib/firebird-sql-mcp`, a hardened systemd unit, a 5-minute health timer that logs to the journal with
priority `err` when `/health?db=1` fails, logrotate for the audit log, and the nginx site with TLS.

## Connecting Claude

claude.ai → Settings → Connectors → Add custom connector → `https://mcp.example.com/mcp`.
The user is redirected to the server's login page, signs in with the MCP account (not a database account) and the
connector receives an OAuth token bound to the account's role.
