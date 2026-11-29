#!/usr/bin/env bash
# Fresh environment + full probe run. Results land in tests/results/*.json and tests/results/run.log
set -euo pipefail
cd "$(dirname "$0")"
docker compose -f ../docker/compose.yml down -v >/dev/null 2>&1 || true
../docker/setup.sh
docker compose -f ../docker/compose.yml exec -T -u www-data app mkdir -p /var/www/archive/naive
for m in Archive ArchiveA NaiveWrapped; do curl -s -o /dev/null -u alice:Test-Pass-alice-1 -X PROPFIND http://localhost:8080/remote.php/dav/files/alice/$m/; done
rm -rf results && mkdir -p results
{
set -e
python3 t_basic.py
python3 t_ops.py
python3 t_fault.py
python3 t_extra.py
python3 t_verify.py
python3 t_edges.py
python3 t_perf.py
for s in nodeapi fclose_fail; do docker compose -f ../docker/compose.yml cp php/$s.php app:/tmp/ >/dev/null; docker compose -f ../docker/compose.yml exec -T -u www-data app php /tmp/$s.php run | tee results/php-$s.json; done
docker compose -f ../docker/compose.yml exec -T -u www-data app php occ app:disable firstrunwizard nextcloud_announcements >/dev/null
node ui_screenshot.js
} 2>&1 | tee results/run.log
