#!/usr/bin/env bash
# Fleet deploy/update for ONE customer box (S7b). Run ON the box from
# the repo root:
#
#   bash scripts/deploy.sh         # update to origin/main
#   bash scripts/deploy.sh --init  # first deploy (skips pre-backup)
#
# Order matters: backup BEFORE anything changes, then the code update,
# after which the NEW deploy.sh takes over (--after-update): hardening
# assertion on the new compose files, build, migrate before the new code
# serves. A failed step aborts the deploy (set -e) — the old containers
# keep running until `up -d` replaces them. After the stack is up: every
# configured chain is armed (scripts/start_chains.py), the nightly
# backup cron line is installed, and the deploy only reports success
# once /health/ready says ready.
set -euo pipefail
# harmless on Linux; keeps Git Bash from rewriting container paths when
# this is rehearsed on a Windows machine (see backup.sh)
export MSYS_NO_PATHCONV=1
export MSYS2_ARG_CONV_EXCL='*'
cd "$(dirname "$0")/.."

COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml"

if [ ! -f .env ]; then
    echo "FEHLER: keine .env — erst anlegen (siehe .env.example)"; exit 1
fi
# the guard must fail on an ABSENT line too — without it compose falls
# back to the supplier_dev default (review find: absent line passed)
if ! grep -qE '^DB_PASSWORD=.+' .env; then
    echo "FEHLER: DB_PASSWORD fehlt in .env"; exit 1
fi
if grep -qE '^DB_PASSWORD=supplier_dev$' .env; then
    echo "FEHLER: DB_PASSWORD ist das Dev-Passwort — auf einer"
    echo "        Kundenbox ist das ein Deploy-Blocker."
    exit 1
fi
DB_PW="$(grep -m1 -E '^DB_PASSWORD=' .env | cut -d= -f2-)"
# the password goes verbatim into DATABASE_URL: URL metacharacters
# (@ : / # ? %) would need percent-encoding there, and a mismatch shows
# up only as an api that cannot log in — generate it URL-safe
case "$DB_PW" in
    *[!A-Za-z0-9_-]*)
        echo "FEHLER: DB_PASSWORD nur aus A-Z a-z 0-9 _ - (steht auch in"
        echo "        DATABASE_URL) — z.B.: openssl rand -hex 24"
        exit 1 ;;
esac
# two copies of one secret: postgres takes DB_PASSWORD, the app takes
# DATABASE_URL. Out of sync = api and worker fail to connect, after the
# old containers are already gone.
DB_URL="$(grep -m1 -E '^DATABASE_URL=' .env || true)"
case "$DB_URL" in
    "DATABASE_URL=postgresql+psycopg://supplier:${DB_PW}@db:5432/supplier_os") ;;
    *)
        echo "FEHLER: DATABASE_URL passt nicht zu DB_PASSWORD — erwartet:"
        echo "        DATABASE_URL=postgresql+psycopg://supplier:<DB_PASSWORD>@db:5432/supplier_os"
        exit 1 ;;
esac
for var in DOMAIN ACME_EMAIL SECRET_KEY BASE_URL REVIEWER_EMAILS; do
    if ! grep -qE "^${var}=." .env; then
        echo "FEHLER: ${var} fehlt in .env"; exit 1
    fi
done
# BASE_URL is not cosmetic: app/main.py gates the Secure cookie flag AND
# the CSRF origin check on it starting with https. An http:// value on a
# customer box silently ships session cookies over plaintext and turns
# the CSRF middleware off, with everything still appearing to work.
if ! grep -qE '^BASE_URL=https://' .env; then
    echo "FEHLER: BASE_URL muss https:// sein — sonst kein Secure-Cookie"
    echo "        und keine CSRF-Prüfung (beide hängen daran)."
    exit 1
fi

# every published port of a rendered compose config that is NOT bound
# to loopback, one per line. Fails CLOSED: a port whose host_ip cannot
# be read counts as public.
public_ports() {
    awk '
        /^[[:space:]]*-[[:space:]]/ { host_ip = "" }
        /^[[:space:]]*host_ip:/     { host_ip = $2 }
        /^[[:space:]]*published:/   { port = $2; gsub(/"/, "", port)
                                      if (host_ip != "127.0.0.1") print port }'
}

case "${1:-}" in
    ""|--init)
        if [ "${1:-}" != "--init" ]; then
            echo "== Backup vor dem Update"
            bash ./scripts/backup.sh pre-deploy
        fi
        echo "== Code aktualisieren"
        git fetch origin
        git reset --hard origin/main
        # everything after the update runs from the NEW deploy.sh: the
        # hardening assertion must judge the compose files that are about
        # to go live (it used to judge the old checkout), and new deploy
        # steps take effect on the deploy that ships them. Every script
        # runs through `bash`, never by its exec bit: `git reset --hard`
        # restores the COMMITTED mode, so an operator's chmod +x does not
        # survive the update (exit 126 at this handover on a Linux box)
        exec bash ./scripts/deploy.sh --after-update
        ;;
    --after-update) ;;
    *) echo "FEHLER: unbekannte Option '$1' (--init oder nichts)"; exit 1 ;;
esac

echo "== Härtungs-Assertion (gerenderte Compose-Konfiguration)"
# rendered WITH the optional monitoring profile, so an opt-in service
# cannot sneak a public port past the check
RENDERED=$($COMPOSE --profile monitoring config)
PUBLIC=$(public_ports <<< "$RENDERED" | sort -u | tr '\n' ' ')
if [ "$PUBLIC" != "443 80 " ]; then
    echo "FEHLER: öffentlich veröffentlichte Ports: ${PUBLIC:-keine}"
    echo "        erlaubt sind genau 80 und 443 (Caddy); alles andere nur"
    echo "        an 127.0.0.1 — Compose-Merge prüfen"
    exit 1
fi
# here-string, not `echo | grep -q`: grep -q exits at the first match,
# a still-writing echo dies of SIGPIPE, and pipefail turned the FOUND
# bind mount into "not found"
if grep -q 'target: /code$' <<< "$RENDERED"; then
    echo "FEHLER: Quellcode-Bind-Mount im Prod-Merge — Compose prüfen"
    exit 1
fi

echo "== Images bauen"
$COMPOSE build

echo "== Volume-Berechtigungen (appuser)"
# Existing named volumes created under earlier root-owned images keep
# root:root ownership across container upgrades; sync them idempotently
# before the non-root api/worker containers write to them.
$COMPOSE run --rm --no-deps -u root api chown -R appuser:appuser /data/raw /code/evidence

echo "== Migrationen"
$COMPOSE run --rm api alembic upgrade head

echo "== Neustart"
$COMPOSE up -d --remove-orphans

echo "== Ketten scharfschalten"
# the worker container runs the same entrypoint on every start; this
# run reports the result here (idempotent, lock-serialized)
$COMPOSE exec -T worker python -m scripts.start_chains

echo "== Nächtliches Backup (cron)"
# idempotent: the marker identifies OUR line, which is replaced on every
# deploy (the repo path may have moved); foreign lines stay untouched
CRON_MARK="# supplier-os nightly backup"
CRON_LINE="10 2 * * * cd $PWD && mkdir -p backups && bash ./scripts/backup.sh nightly >> backups/backup.log 2>&1 $CRON_MARK"
if command -v crontab >/dev/null 2>&1; then
    { crontab -l 2>/dev/null | grep -vF "$CRON_MARK" || true
      echo "$CRON_LINE"; } | crontab -
    crontab -l | grep -F "$CRON_MARK"
else
    echo "WARNUNG: kein crontab auf dieser Box — nächtliches Backup NICHT"
    echo "         eingerichtet. Zeile von Hand eintragen:"
    echo "  $CRON_LINE"
fi

echo "== Bereitschaft (/health/ready)"
READY_PROBE='import json, sys
from app.health import readiness
report = readiness()
print(json.dumps(report))
sys.exit(0 if report["status"] == "ready" else 1)'
for attempt in 1 2 3 4 5 6 7 8 9 10 11 12; do
    if $COMPOSE exec -T api python -c "$READY_PROBE"; then
        break
    fi
    if [ "$attempt" = 12 ]; then
        echo "FEHLER: Stack nach 60 s nicht bereit — siehe Bericht oben,"
        echo "        '$COMPOSE logs worker api'"
        exit 1
    fi
    sleep 5
done

echo "== Status"
$COMPOSE ps
echo "Deploy fertig: $(git rev-parse --short HEAD)"
