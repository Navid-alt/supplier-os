#!/usr/bin/env bash
# Restore drill / disaster recovery (S7c).
#
#   bash scripts/restore.sh backups/db-nightly-XXXX.sql.gz          # real
#   bash scripts/restore.sh backups/db-XXXX.sql.gz --drill \
#       [backups/rawstore-XXXX.tar.gz backups/evidence-XXXX.tar.gz]
#
# The drill mode is what the S7 checklist requires quarterly: restore
# into a scratch database and count rows — an untested backup is a
# hope, not a backup. The drill NEVER writes to the live side: the dump
# goes into supplier_os_drill (dropped again on exit, also on failure),
# the file archives are only listed on the host, and the one thing it
# sends to supplier_os and the containers' directories is a count for
# the comparison. Real mode REFUSES to run while the api/worker
# containers are up (a live writer during restore corrupts silently).
set -euo pipefail
# Git Bash would rewrite '/data/raw' into a Windows path on its way to
# docker (see backup.sh). Harmless on Linux.
export MSYS_NO_PATHCONV=1
export MSYS2_ARG_CONV_EXCL='*'
cd "$(dirname "$0")/.."

DUMP="${1:?Pfad zur db-*.sql.gz angeben}"
MODE="${2:-real}"
DRILL_DB="supplier_os_drill"

fail() {
    echo "FEHLER: $*" >&2
    exit 1
}

# fail CLOSED on the mode too: a mistyped '--dril' used to fall through
# to the destructive branch
case "$MODE" in
    real|--drill) ;;
    *) fail "unbekannter Modus '$MODE' — '--drill' oder nichts (echt)" ;;
esac

COMPOSE="docker compose"
if docker compose -f docker-compose.yml -f docker-compose.prod.yml \
        ps --status running --quiet caddy 2>/dev/null | grep -q .; then
    COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml"
fi

# PROVE the dump is readable, complete and single-database BEFORE any
# database is dropped: gunzip -t catches a truncated or corrupt archive
# while there is still something to fall back to, the pg_dump footer
# catches a dump cut short, and a dump that switches databases
# (\connect, CREATE/DROP DATABASE — a pg_dumpall or `pg_dump -C`) would
# carry a DRILL straight into the live supplier_os.
check_dump() {
    local counts complete switches
    gunzip -t "$DUMP" || fail "$DUMP ist unlesbar — nichts angefasst"
    counts=$(gunzip -c "$DUMP" | awk '
        /PostgreSQL database dump complete/                     { c = 1 }
        /^(\\connect|\\c |CREATE DATABASE|DROP DATABASE)/       { s++ }
        END { print c + 0, s + 0 }')
    read -r complete switches <<< "$counts"
    [ "$complete" = "1" ] \
        || fail "$DUMP ist unvollständig (pg_dump-Fußzeile fehlt)"
    [ "$switches" = "0" ] \
        || fail "$DUMP wechselt die Datenbank (\\connect / CREATE" \
                "DATABASE) — nur Dumps aus backup.sh verwenden"
}

# tab-separated "table<TAB>rows" for every public table of database $1;
# SELECTs only (psql \gexec runs the generated count statements)
table_counts() {
    echo "SELECT format('SELECT %L, count(*) FROM public.%I', tablename,
                        tablename)
            FROM pg_tables WHERE schemaname = 'public'
           ORDER BY tablename \gexec" \
        | $COMPOSE exec -T db psql -X -q -tA -F $'\t' -U supplier -d "$1"
}

check_dump

if [ "$MODE" = "--drill" ]; then
    shift 2
    for archive in "$@"; do
        [ -f "$archive" ] || fail "Archiv $archive nicht gefunden"
    done
    echo "== DRILL: restore nach $DRILL_DB (Live-DB unberührt)"
    # dropped on ANY exit — a failed drill must not leave a second,
    # stale copy of the customer data lying around
    trap '$COMPOSE exec -T db psql -X -q -U supplier -d postgres \
        -c "DROP DATABASE IF EXISTS $DRILL_DB" >/dev/null 2>&1 || true' EXIT
    $COMPOSE exec -T db psql -X -q -U supplier -d postgres \
        -c "DROP DATABASE IF EXISTS $DRILL_DB" \
        -c "CREATE DATABASE $DRILL_DB"
    gunzip -c "$DUMP" | $COMPOSE exec -T db psql -X -q -U supplier \
        -v ON_ERROR_STOP=1 -d "$DRILL_DB" >/dev/null

    echo "== Zeilenzählung (Drill vs Live)"
    DRILL_COUNTS=$(table_counts "$DRILL_DB" | tr -d '\r')
    LIVE_COUNTS=$(table_counts supplier_os | tr -d '\r' || true)
    TABLES=$(printf '%s\n' "$DRILL_COUNTS" | grep -c . || true)
    [ "$TABLES" -ge 1 ] || fail "Drill-DB hat keine einzige Tabelle"
    case $'\n'"$DRILL_COUNTS"$'\n' in
        *$'\n'"alembic_version"$'\t'"1"$'\n'*) ;;
        *) fail "Drill-DB ohne alembic_version — Dump unvollständig" ;;
    esac
    awk -F '\t' 'NR == FNR { live[$1] = $2; next }
                 { printf "  %-28s drill=%-8s live=%s\n", $1, $2,
                          ($1 in live ? live[$1] : "n/a") }' \
        <(printf '%s\n' "$LIVE_COUNTS") <(printf '%s\n' "$DRILL_COUNTS")
    echo "  $TABLES Tabellen wiederhergestellt"

    for archive in "$@"; do
        case "$(basename "$archive")" in
            rawstore-*) live_dir=/data/raw ;;
            evidence-*) live_dir=/code/evidence ;;
            *) fail "$archive: weder rawstore- noch evidence-Archiv" ;;
        esac
        echo "== Archiv prüfen: $archive"
        counts=$(tar -tzf "$archive" | awk '
            { n++ } !/\/$/ { f++ }
            END { print n + 0, f + 0 }') \
            || fail "$archive ist kein lesbares tar.gz"
        read -r entries files <<< "$counts"
        [ "$entries" -ge 1 ] || fail "$archive ist LEER (0 Einträge)"
        live=$($COMPOSE exec -T api sh -c "find '$live_dir' -type f | wc -l" \
            | tr -d ' \r' || echo "n/a")
        echo "  $entries Einträge, $files Dateien (live $live_dir: $live)"
    done
    echo "Drill fertig — Scratch-DB wird entfernt."
else
    # fail CLOSED: if we cannot PROVE the writers are stopped, refuse
    # (review find: a compose error read as 'nothing running')
    if ! RUNNING=$($COMPOSE ps --services --status running); then
        echo "FEHLER: Container-Status nicht ermittelbar — Abbruch"
        exit 1
    fi
    # here-string: `echo | grep -q` under pipefail can read a match as
    # a miss (SIGPIPE on the writer) — never in the guard before a DROP
    if grep -qE 'api|worker' <<< "$RUNNING"; then
        echo "FEHLER: api/worker laufen — erst stoppen:"
        echo "  docker compose stop api worker"
        exit 1
    fi
    echo "== ECHTER RESTORE nach supplier_os"
    $COMPOSE exec -T db psql -X -U supplier -d postgres \
        -c "DROP DATABASE IF EXISTS supplier_os" \
        -c "CREATE DATABASE supplier_os"
    gunzip -c "$DUMP" | $COMPOSE exec -T db psql -X -q -U supplier \
        -v ON_ERROR_STOP=1 -d supplier_os
    echo "Restore fertig."
    echo
    echo "NICHT vergessen:"
    echo "  1) raw_store/ und evidence/ aus dem passenden Archiv"
    echo "     zurückspielen — backup.sh sichert sie mit, die DB allein"
    echo "     ist ohne sie unvollständig (archivierte Bekanntmachungen,"
    echo "     eingereichte Pakete, Nachweisdateien):"
    echo "       $COMPOSE run --rm -T --no-deps -u root api sh -c \\"
    echo "         'tar xzf - -C /data && chown -R appuser:appuser /data/raw' \\"
    echo "         < backups/rawstore-XXXX.tar.gz"
    echo "       $COMPOSE run --rm -T --no-deps -u root api sh -c \\"
    echo "         'tar xzf - -C /code && chown -R appuser:appuser /code/evidence' \\"
    echo "         < backups/evidence-XXXX.tar.gz"
    echo "  2) Container starten — auf einer PROD-Box mit beiden Dateien:"
    echo "       docker compose -f docker-compose.yml \\"
    echo "         -f docker-compose.prod.yml up -d"
    echo "     (ein blankes 'docker compose up -d' lädt die DEV-Override:"
    echo "      offener DB-Port, --reload, Source-Bind — nie auf prod)"
fi
