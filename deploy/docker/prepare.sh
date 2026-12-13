#!/usr/bin/env bash
# Przygotowanie ./dane i .env dla docker compose. Uruchom z katalogu repozytorium; idempotentny (nie nadpisuje).
#
#   ./deploy/docker/prepare.sh                         # TEST: bez domeny, serwer tylko na 127.0.0.1:8765
#   DOMENA=mcp.example.com ./deploy/docker/prepare.sh   # PRODUKCJA: publiczny https://DOMENA
#
# Kontener działa jako bieżący użytkownik (APP_UID/APP_GID w .env) — pliki w ./dane są Twoje, bez sudo/chown.
set -euo pipefail
cd "$(dirname "$0")/../.."
DOMENA="${DOMENA:-}"
APP_UID="${APP_UID:-$(id -u)}"
APP_GID="${APP_GID:-$(id -g)}"

mkdir -p dane/config dane/stan dane/certbot/conf dane/certbot/www
chmod 700 dane dane/config

# --- .env (zmienne dla docker compose) ---
if [ ! -f .env ]; then
  {
    echo "# Firebird SQL MCP — zmienne docker compose (NIE commitować)"
    echo "APP_UID=$APP_UID"
    echo "APP_GID=$APP_GID"
    if [ -n "$DOMENA" ]; then
      echo "DOMENA=$DOMENA"
    else
      echo "# TEST: adres przez tunel SSH (ssh -L 8765:127.0.0.1:8765 …). Na produkcji usuń i ustaw DOMENA."
      echo "FIREBIRD_MCP_PUBLIC_URL=http://127.0.0.1:8765"
      echo "# DOMENA=mcp.example.com"
    fi
    echo "# CLOUDFLARE_TUNNEL_TOKEN=   # tylko wariant Cloudflare"
  } > .env
  chmod 600 .env
  echo "utworzono .env ($([ -n "$DOMENA" ] && echo "produkcja: $DOMENA" || echo "TEST: http://127.0.0.1:8765"))"
fi

# --- konfiguracja serwera ---
if [ ! -f dane/config/config.toml ]; then
  PUB="${DOMENA:+https://$DOMENA}"; PUB="${PUB:-http://127.0.0.1:8765}"
  HOSTY="\"127.0.0.1:8765\", \"localhost:8765\"${DOMENA:+, \"$DOMENA\"}"
  sed -e '/^\[serwer\]/,/^\[/ s#^host = .*#host = "0.0.0.0"#' \
      -e "s#^public_url = .*#public_url = \"$PUB\"#" \
      -e "s#^allowed_hosts = .*#allowed_hosts = [$HOSTY]#" \
      -e 's#^zaufane_proxy = .*#zaufane_proxy = "172.30.0.0/24"#' \
      -e 's#^stan_dir = .*#stan_dir = "/var/lib/firebird-sql-mcp"#' \
      -e 's#^plik_uzytkownikow = .*#plik_uzytkownikow = "/etc/firebird-sql-mcp/uzytkownicy.toml"#' \
      -e 's#^plik_hasla = .*#plik_hasla = "/etc/firebird-sql-mcp/db.env"#' \
      -e 's|^# opisy = .*|opisy = "/etc/firebird-sql-mcp/opisy.toml"|' \
      config/config.example.toml > dane/config/config.toml
  echo "utworzono dane/config/config.toml — sprawdź [baza.lata]"
fi
if [ ! -f dane/config/db.env ]; then
  printf 'FB_USER=MCP_READER\nFB_PASSWORD=ZMIEN_MNIE\n' > dane/config/db.env
  echo "utworzono dane/config/db.env — WPISZ login/hasło do bazy (nano dane/config/db.env)"
fi
[ -f dane/config/opisy.toml ] || cp firebird_sql_mcp/katalog/opisy.toml dane/config/opisy.toml
touch dane/config/uzytkownicy.toml
chmod 600 dane/config/db.env dane/config/uzytkownicy.toml dane/config/config.toml

if [ "$(id -u)" != "$APP_UID" ]; then
  echo "UWAGA: APP_UID=$APP_UID ≠ bieżący użytkownik — ustaw właściciela: sudo chown -R $APP_UID:$APP_GID dane/config dane/stan"
fi
grep -q "ZMIEN_MNIE" dane/config/db.env && echo ">>> Następny krok: nano dane/config/db.env (login i hasło do bazy)"
echo "gotowe: dane/ i .env (kontener jako uid $APP_UID)"
