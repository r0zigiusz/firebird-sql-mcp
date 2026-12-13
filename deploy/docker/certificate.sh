#!/usr/bin/env bash
# Pierwsze wystawienie certyfikatu Let's Encrypt dla wariantu nginx (Docker).
# Problem jajka i kury: nginx nie wystartuje bez certyfikatu, a certbot potrzebuje działającego nginx (HTTP).
# Rozwiązanie: tymczasowy certyfikat self-signed → start nginx → certbot (webroot) → podmiana → reload.
#   ./deploy/docker/certificate.sh   (opcjonalnie CERTBOT_EMAIL=admin@example.com — Lets Encrypt i tak nie wysyła już przypomnień)
set -euo pipefail
cd "$(dirname "$0")/../.."
source .env
: "${DOMENA:?brak DOMENA w .env}"
if [ -n "${CERTBOT_EMAIL:-}" ]; then KONTAKT=(--email "$CERTBOT_EMAIL"); else KONTAKT=(--register-unsafely-without-email); fi
LIVE="dane/certbot/conf/live/$DOMENA"

if [ -f "$LIVE/fullchain.pem" ] && ! grep -q "tymczasowy" "$LIVE/.tymczasowy" 2>/dev/null; then
  echo "Certyfikat dla $DOMENA już jest."; exit 0
fi

echo "== tymczasowy certyfikat"
mkdir -p "$LIVE"
docker run --rm -v "$PWD/dane/certbot/conf:/etc/letsencrypt" --entrypoint sh nginx:1.27-alpine -c \
  "apk add --no-cache openssl >/dev/null && openssl req -x509 -nodes -newkey rsa:2048 -days 1 -subj /CN=$DOMENA \
   -keyout /etc/letsencrypt/live/$DOMENA/privkey.pem -out /etc/letsencrypt/live/$DOMENA/fullchain.pem"
echo tymczasowy > "$LIVE/.tymczasowy"

echo "== start nginx"
docker compose --profile nginx up -d nginx

echo "== usunięcie tymczasowego i certbot"
# pliki należą do roota (utworzone w kontenerze) — usuwamy też z kontenera
docker compose --profile nginx run --rm --entrypoint sh certbot -c \
  "rm -rf /etc/letsencrypt/live/$DOMENA /etc/letsencrypt/archive/$DOMENA /etc/letsencrypt/renewal/$DOMENA.conf"
docker compose --profile nginx run --rm --entrypoint certbot certbot certonly --webroot -w /var/www/certbot \
  -d "$DOMENA" "${KONTAKT[@]}" --agree-tos --no-eff-email --non-interactive

echo "== reload nginx"
docker compose --profile nginx exec nginx nginx -s reload
echo "Gotowe: https://$DOMENA"
