#!/usr/bin/env bash
# Bring up Nextcloud, create test users/groups, enable the probe app.
set -euo pipefail
cd "$(dirname "$0")"
docker compose up -d
occ() { docker compose exec -T -u www-data app php occ "$@"; }
echo "waiting for install..."
for i in $(seq 1 120); do
  if occ status 2>/dev/null | grep -q 'installed: true'; then break; fi; sleep 5
done
occ status
docker compose exec -T app sh -c 'chown www-data:www-data /var/www/archive'
for u in alice bob clara; do
  docker compose exec -T -u www-data -e OC_PASS="Test-Pass-$u-1" app php occ user:add --password-from-env "$u" || true
done
occ group:add archive || true
occ group:adduser archive alice; occ group:adduser archive bob
occ config:system:set loglevel --value=1 --type=integer
occ config:system:set filelocking.debug --value=false --type=boolean
occ app:enable evidencearchive
occ app:list | grep -A1 evidencearchive || true
