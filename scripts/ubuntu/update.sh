#!/bin/bash
# Update PI - Licensing Service on the Ubuntu server to the latest version on GitHub.
# Run as yourself (not with sudo) from the app folder:  ./scripts/ubuntu/update.sh
# It backs up the database first, then pulls, installs new packages, updates the tables and restarts the
# service and the support mailbox reader. The keys folder is never touched.
set -euo pipefail
cd "$(dirname "$0")/../.."
APP_DIR="$(pwd)"
APP_USER=piapps
SERVICES="pi-licensing pi-licensing-mail"
as_app() { sudo -u "$APP_USER" -H "$@"; }
manage() { as_app "$APP_DIR/.venv/bin/python" "$APP_DIR/manage.py" "$@"; }
say() { printf "\n\033[1m==> %s\033[0m\n" "$1"; }

DB="$(sudo grep -E '^POSTGRES_DB=' .env 2>/dev/null | cut -d= -f2)"; DB="${DB:-pi_licensing}"

say "Backup before the update"
as_app mkdir -p "$APP_DIR/backups"
FILE="$APP_DIR/backups/licensing-$(date +%Y%m%d-%H%M).dump"
as_app pg_dump -Fc -f "$FILE" "$DB"
as_app bash -c "ls -1t '$APP_DIR'/backups/licensing-*.dump | tail -n +31 | xargs -r rm --"   # keep the last 30
echo "Backup written: $FILE"

say "Getting the latest version"
as_app git -C "$APP_DIR" pull --ff-only

say "New Python packages (if any)"
as_app "$APP_DIR/.venv/bin/pip" install -q -r requirements.txt

say "Updating tables"
manage migrate --noinput -v0
manage collectstatic --noinput -v0

say "Restarting"
sudo systemctl daemon-reload
sudo systemctl restart $SERVICES
sleep 2
failed=""
for s in $SERVICES; do systemctl is-active --quiet "$s" || failed="$failed $s"; done
if [ -n "$failed" ]; then
  for s in $failed; do echo "Did not start: $s (see  journalctl -u $s -n 50)"; done
  exit 1
fi
echo "Running: $(as_app git -C "$APP_DIR" log -1 --format='%h %s')"
