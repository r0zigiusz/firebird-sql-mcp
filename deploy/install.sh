#!/usr/bin/env bash
# Instalacja / aktualizacja Firebird SQL MCP na Debian/Ubuntu. Idempotentny — można uruchamiać ponownie przy aktualizacji.
#   sudo DOMENA=mcp.example.com ./deploy/install.sh
# Uruchamiać z katalogu repozytorium (tam gdzie pyproject.toml).
set -euo pipefail
DOMENA="${DOMENA:?Ustaw DOMENA, np. mcp.example.com}"
APP=/opt/firebird-sql-mcp ETC=/etc/firebird-sql-mcp VAR=/var/lib/firebird-sql-mcp USR=firebird-sql-mcp
SRC="$(cd "$(dirname "$0")/.." && pwd)"
[ "$(id -u)" = 0 ] || { echo "Uruchom przez sudo"; exit 1; }

echo "== pakiety"
apt-get update -qq
apt-get install -y -qq nginx certbot python3-certbot-nginx curl ca-certificates logrotate >/dev/null

echo "== użytkownik i katalogi"
id -u $USR >/dev/null 2>&1 || useradd --system --home $VAR --shell /usr/sbin/nologin $USR
install -d -o root -g $USR -m 750 $ETC
install -d -o $USR -g $USR -m 750 $VAR
install -d -o root -g root -m 755 $APP

echo "== kod"
rsync -a --delete --exclude .venv --exclude var --exclude 'config/*.toml' --exclude '.pytest_cache' \
      --exclude '__pycache__' "$SRC/" $APP/
if ! command -v uv >/dev/null; then curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh; fi
cd $APP
UV_PYTHON_INSTALL_DIR=/opt/uv-python uv sync --frozen --no-dev --no-editable --python 3.12
chown -R root:root $APP

echo "== konfiguracja (tylko jeśli brak)"
if [ ! -f $ETC/config.toml ]; then
  sed -e "s#^host = \"127.0.0.1\"#host = \"127.0.0.1\"#" \
      -e "s#^public_url = .*#public_url = \"https://$DOMENA\"#" \
      -e "s#^allowed_hosts = .*#allowed_hosts = [\"$DOMENA\"]#" \
      -e "s#^stan_dir = .*#stan_dir = \"$VAR\"#" \
      -e "s#^plik_uzytkownikow = .*#plik_uzytkownikow = \"$ETC/uzytkownicy.toml\"#" \
      -e "s#^plik_hasla = .*#plik_hasla = \"$ETC/db.env\"#" \
      config/config.example.toml > $ETC/config.toml
  echo "   UTWORZONO $ETC/config.toml — sprawdź [baza.lata] i okno_serwisowe"
fi
if [ ! -f $ETC/db.env ]; then
  printf 'FB_USER=MCP_READER\nFB_PASSWORD=ZMIEN_MNIE\n' > $ETC/db.env
  echo "   UTWORZONO $ETC/db.env — wpisz hasło MCP_READER"
fi
[ -f $ETC/opisy.toml ] || cp firebird_sql_mcp/katalog/opisy.toml $ETC/opisy.toml
grep -q '^opisy = ' $ETC/config.toml || sed -i "s|^# opisy = .*|opisy = \"$ETC/opisy.toml\"|" $ETC/config.toml
chown root:$USR $ETC/opisy.toml && chmod 640 $ETC/opisy.toml
touch $ETC/uzytkownicy.toml
chown root:$USR $ETC/config.toml && chmod 640 $ETC/config.toml
chown $USR:$USR $ETC/db.env $ETC/uzytkownicy.toml && chmod 600 $ETC/db.env $ETC/uzytkownicy.toml

echo "== systemd"
install -m 644 deploy/firebird-sql-mcp.service /etc/systemd/system/firebird-sql-mcp.service
install -m 644 deploy/firebird-sql-mcp-health.service /etc/systemd/system/
install -m 644 deploy/firebird-sql-mcp-health.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable firebird-sql-mcp firebird-sql-mcp-health.timer >/dev/null
systemctl restart firebird-sql-mcp
systemctl start firebird-sql-mcp-health.timer

echo "== logrotate"
install -m 644 deploy/logrotate-firebird-sql-mcp /etc/logrotate.d/firebird-sql-mcp

echo "== nginx + certyfikat"
install -d /var/www/certbot
if [ ! -f /etc/letsencrypt/live/$DOMENA/fullchain.pem ]; then
  : "${CERTBOT_EMAIL:?Ustaw CERTBOT_EMAIL (powiadomienia LetsEncrypt) — wymagane przy pierwszej instalacji}"
  # etap 1: sam HTTP (ACME), żeby nginx wystartował bez certyfikatu
  sed -n '/^server {/,/^}/p' deploy/nginx/firebird-sql-mcp.conf | sed -n '1,/^}/p' | sed "s/mcp\.example\.com/$DOMENA/g" \
      > /etc/nginx/sites-available/firebird-sql-mcp.conf
  ln -sf /etc/nginx/sites-available/firebird-sql-mcp.conf /etc/nginx/sites-enabled/firebird-sql-mcp.conf
  nginx -t && systemctl reload nginx
  certbot certonly --webroot -w /var/www/certbot -d "$DOMENA" --email "$CERTBOT_EMAIL" --agree-tos --non-interactive
fi
# etap 2: pełna konfiguracja z TLS
sed "s/mcp\.example\.com/$DOMENA/g" deploy/nginx/firebird-sql-mcp.conf > /etc/nginx/sites-available/firebird-sql-mcp.conf
ln -sf /etc/nginx/sites-available/firebird-sql-mcp.conf /etc/nginx/sites-enabled/firebird-sql-mcp.conf
nginx -t && systemctl reload nginx
# odnowienie certyfikatu: certbot.timer (pakiet) + przeładowanie nginx po odnowieniu
install -d /etc/letsencrypt/renewal-hooks/deploy
printf '#!/bin/sh\nsystemctl reload nginx\n' > /etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh
chmod +x /etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh

sleep 2
curl -fsS http://127.0.0.1:8765/health?db=1 && echo || echo "UWAGA: /health?db=1 nie przechodzi — sprawdź journalctl -u firebird-sql-mcp"
echo "Gotowe. Konta: sudo $APP/.venv/bin/python -m firebird_sql_mcp.admin --plik $ETC/uzytkownicy.toml dodaj LOGIN --rola sales --generuj"
