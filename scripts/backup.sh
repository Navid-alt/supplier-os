#!/usr/bin/env bash
# Nightly backup (S7c): DB dump + raw_store + evidence, 30-day
# retention. deploy.sh installs the cron line on the box:
#
#   10 2 * * * cd /opt/supplier-os && bash ./scripts/backup.sh nightly
#
# BACKUP_DIR (default ./backups) is the local staging area; if
# BACKUP_REMOTE is set in .env (an SSH target like
# u123456@u123456.your-storagebox.de:supplier-os/ — Storage Box: set
# BACKUP_REMOTE_PORT=23), every archive is shipped there after writing
# and the remote side is pruned to the same retention. The DB is the
# truth; raw_store and evidence are part of the legal record (archived
# notices, submitted packages) and back up alongside it.
#
# Every archive is VERIFIED before it counts: a silently empty archive
# is worse than a failed backup, because retention later promotes it to
# "the last good copy" (the 2026-08-09 drill's rawstore tar was 20 bytes
# with 0 entries and nobody noticed).
set -euo pipefail
# Git Bash (Windows dev boxes) rewrites POSIX-looking arguments into
# Windows paths before docker sees them: `-C /data` reached the
# container as 'C:/Program Files/Git/data', tar archived nothing and
# exited into an empty gzip. Harmless on Linux.
export MSYS_NO_PATHCONV=1
export MSYS2_ARG_CONV_EXCL='*'
cd "$(dirname "$0")/.."

LABEL="${1:-manual}"
case "$LABEL" in
    ''|*[!A-Za-z0-9_-]*)
        echo "FEHLER: Label nur aus A-Z a-z 0-9 _ - (Dateinamen)"; exit 1 ;;
esac
# UTC with Z: retention compares stamps from the NAME across DST
STAMP="$(date -u +%Y%m%d-%H%M%SZ)"

# BACKUP_REMOTE/BACKUP_DIR live in .env — cron does not inherit a
# shell profile (review find: 'set in .env' was never actually read).
#
# Read as literal KEY=VALUE, NEVER `. ./.env`: a .env is a config file,
# not a shell script, and real passwords contain shell metacharacters.
# A password with an unbalanced single quote (an ordinary generated
# password) makes `. ./.env` die mid-file, which under `set -e` aborted
# the whole backup and silently dropped every variable after it.
if [ -f .env ]; then
    while IFS= read -r line || [ -n "$line" ]; do
        # skip blanks, comments and anything that is not a plain KEY=
        case "$line" in ''|'#'*) continue ;; esac
        case "$line" in *=*) ;; *) continue ;; esac
        key="${line%%=*}"
        value="${line#*=}"
        case "$key" in ''|[0-9]*|*[!A-Za-z0-9_]*) continue ;; esac
        # an explicitly exported variable wins over .env (a drill or a
        # one-off run points BACKUP_DIR elsewhere without editing .env)
        if [ -n "${!key+set}" ] && [ -n "${!key}" ]; then continue; fi
        # strip ONE layer of matching quotes, then take the rest verbatim
        case "$value" in
            \"*\") value="${value#\"}"; value="${value%\"}" ;;
            \'*\') value="${value#\'}"; value="${value%\'}" ;;
        esac
        export "$key=$value"
    done < .env
fi

# resolved AFTER .env so a configured directory is the one created —
# previously the default was created and the configured path was used
# unmade, so the very first redirect failed under `set -e`
BACKUP_DIR="${BACKUP_DIR:-./backups}"
mkdir -p "$BACKUP_DIR"
# this run's in-flight files go on ANY exit; a verified archive has
# already been renamed out of the pattern by then
trap 'rm -f "$BACKUP_DIR"/.*-"$LABEL-$STAMP".*.tmp' EXIT
KEEP_DAYS="${BACKUP_KEEP_DAYS:-30}"
MIN_KEEP="${BACKUP_MIN_KEEP:-7}"

# prod stack = Caddy running under the prod project; else dev
COMPOSE="docker compose"
if docker compose -f docker-compose.yml -f docker-compose.prod.yml \
        ps --status running --quiet caddy 2>/dev/null | grep -q .; then
    COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml"
fi

fail() {
    echo "FEHLER: $*" >&2
    exit 1
}

# pg_dump writes the "dump complete" footer as its LAST act: a dump cut
# short by a dropped connection, a full disk or a killed exec has none.
# One pass over the archive; gunzip failure fails the pipeline.
verify_dump() {
    local counts tables complete
    counts=$(gunzip -c "$1" | awk '
        /^CREATE TABLE /                      { t++ }
        /PostgreSQL database dump complete/   { c = 1 }
        END { print t + 0, c + 0 }') \
        || fail "$1 ist kein lesbares gzip"
    read -r tables complete <<< "$counts"
    [ "$complete" = "1" ] || fail "$1: Dump unvollständig (Fußzeile fehlt)"
    [ "$tables" -ge 1 ] || fail "$1: Dump enthält keine einzige Tabelle"
    echo "  geprüft: $tables Tabellen, $(wc -c < "$1" | tr -d ' ') Bytes"
}

# $1 archive, $2 regular files in the source counted BEFORE tar ran.
# >= 1 entry always (the top directory itself); files must be there
# when the source had files. Fewer files than counted = WARNING only:
# the weekly redaction scrub may delete files while tar runs.
verify_tar() {
    local counts entries files
    counts=$(tar -tzf "$1" | awk '
        { n++ } !/\/$/ { f++ }
        END { print n + 0, f + 0 }') \
        || fail "$1 ist kein lesbares tar.gz"
    read -r entries files <<< "$counts"
    [ "$entries" -ge 1 ] || fail "$1: Archiv ist LEER (0 Einträge) —" \
        "Pfad im Container prüfen"
    if [ "$2" -gt 0 ] && [ "$files" -eq 0 ]; then
        fail "$1: Quelle hat $2 Dateien, Archiv keine einzige"
    fi
    if [ "$files" -lt "$2" ]; then
        echo "  WARNUNG: $files von $2 Dateien im Archiv (gleichzeitig" \
             "gelöscht?)"
    fi
    echo "  geprüft: $entries Einträge, $files Dateien (Quelle: $2)"
}

source_files() {
    $COMPOSE exec -T api sh -c "find '$1' -type f | wc -l" | tr -d ' \r'
}

# archive one container directory ($1 parent, $2 name) as $3-kind
backup_dir() {
    local parent="$1" name="$2" kind="$3" before tmp final
    before=$(source_files "$parent/$name") \
        || fail "Dateien in $parent/$name nicht zählbar"
    case "$before" in ''|*[!0-9]*) fail "Dateizählung unlesbar: '$before'" ;; esac
    tmp="$BACKUP_DIR/.$kind-$LABEL-$STAMP.tar.gz.tmp"
    final="$BACKUP_DIR/$kind-$LABEL-$STAMP.tar.gz"
    # GNU tar exits 1 when a file is added or removed while it reads the
    # directory ("file changed as we read it" / "File removed before we
    # read it") — routine on a live raw store (intake every minute, the
    # redaction scrub). That archive is still a copy: verify_tar decides.
    # 2+ is fatal. Treating 1 as fatal aborted the whole night before the
    # off-site copy of the already verified dump and the dead-man ping.
    local status=0
    $COMPOSE exec -T api tar czf - -C "$parent" "$name" > "$tmp" \
        || status=$?
    case "$status" in
        0) ;;
        1) echo "  WARNUNG: $parent/$name änderte sich während tar lief" \
                "(tar-Status 1) — Archiv wird geprüft" ;;
        *) fail "tar von $parent/$name im Container fehlgeschlagen" \
                "(Status $status)" ;;
    esac
    verify_tar "$tmp" "$before"
    mv "$tmp" "$final"
}

# the retention decision is testable Python (scripts/backup_retention.py,
# stdlib only); BACKUP_PYTHON > a working python3 on the box > the api
# container (which carries the same file)
retention() {
    if [ -n "${BACKUP_PYTHON:-}" ]; then
        "$BACKUP_PYTHON" scripts/backup_retention.py "$@"
    elif python3 -c '' >/dev/null 2>&1; then
        python3 scripts/backup_retention.py "$@"
    else
        $COMPOSE exec -T api python scripts/backup_retention.py "$@"
    fi
}

echo "== DB dump"
# tmp-then-mv: a failed dump must never leave a plausible-looking
# archive that retention later promotes to 'the last good copy'
TMP="$BACKUP_DIR/.db-$LABEL-$STAMP.sql.gz.tmp"
$COMPOSE exec -T db pg_dump -U supplier -d supplier_os | gzip > "$TMP" \
    || fail "pg_dump fehlgeschlagen"
verify_dump "$TMP"
mv "$TMP" "$BACKUP_DIR/db-$LABEL-$STAMP.sql.gz"

echo "== raw_store + evidence"
backup_dir /data raw rawstore
if $COMPOSE exec -T api test -d /code/evidence 2>/dev/null; then
    backup_dir /code evidence evidence
fi

if [ -n "${BACKUP_REMOTE:-}" ]; then
    # trailing slash = "the contents of"; but 'host:' (the login's home)
    # must never become 'host:/' (the filesystem root)
    case "$BACKUP_REMOTE" in
        *:|*/) REMOTE="$BACKUP_REMOTE" ;;
        *) REMOTE="$BACKUP_REMOTE/" ;;
    esac
    case "$REMOTE" in
        rsync://*|*::*)
            fail "BACKUP_REMOTE muss ein SSH-Ziel sein (user@host:pfad/)" \
                 "oder ein lokaler Pfad — kein rsync-Daemon" ;;
    esac
    SSH="ssh"
    if [ -n "${BACKUP_REMOTE_PORT:-}" ]; then
        SSH="ssh -p $BACKUP_REMOTE_PORT"
    fi
    echo "== Versand an $REMOTE"
    # additive only (never --delete: that mirrors a possibly empty local
    # dir onto the only off-site copy); dotfiles are in-flight .tmp files
    rsync -a -e "$SSH" --exclude='.*' --include='*.gz' --exclude='*' \
        "$BACKUP_DIR/" "$REMOTE"

    echo "== Aufbewahrung remote ($KEEP_DAYS Tage, min. $MIN_KEEP je Art)"
    # decided from the REMOTE listing itself, so the just-shipped
    # archives are what the min-keep guard counts
    LISTING=$(rsync --list-only -e "$SSH" "$REMOTE") \
        || fail "Remote-Liste nicht lesbar — nichts gelöscht"
    DOOMED=$(retention --format rsync --keep-days "$KEEP_DAYS" \
        --min-keep "$MIN_KEEP" <<< "$LISTING")
    if [ -n "$DOOMED" ]; then
        case "$REMOTE" in
            *:*)
                RHOST="${REMOTE%%:*}"
                RPATH="${REMOTE#*:}"
                SFTP_PORT=()
                if [ -n "${BACKUP_REMOTE_PORT:-}" ]; then
                    SFTP_PORT=(-P "$BACKUP_REMOTE_PORT")
                fi
                # names are validated by the retention script (backup.sh's
                # own pattern: no quotes, no slashes)
                while IFS= read -r name; do
                    printf 'rm "%s%s"\n' "$RPATH" "$name"
                done <<< "$DOOMED" | sftp -q -b - \
                    ${SFTP_PORT[@]+"${SFTP_PORT[@]}"} "$RHOST"
                ;;
            *)
                while IFS= read -r name; do
                    rm -f -- "$REMOTE$name"
                done <<< "$DOOMED"
                ;;
        esac
    fi
else
    echo "HINWEIS: BACKUP_REMOTE nicht gesetzt — Backups liegen NUR"
    echo "         lokal auf dieser Box"
fi

echo "== Aufbewahrung lokal ($KEEP_DAYS Tage, min. $MIN_KEEP je Art)"
DOOMED=$(find "$BACKUP_DIR" -maxdepth 1 -type f -name '*.gz' \
    -printf '%s %f\n' | retention --format plain \
    --keep-days "$KEEP_DAYS" --min-keep "$MIN_KEEP")
if [ -n "$DOOMED" ]; then
    while IFS= read -r name; do
        rm -f -- "$BACKUP_DIR/$name"
    done <<< "$DOOMED"
fi

# optional dead-man switch: an Uptime Kuma PUSH monitor alerts when this
# ping stops arriving — a backup that silently stops running is only
# otherwise discovered on the day it is needed
if [ -n "${BACKUP_PING_URL:-}" ]; then
    curl -fsS -m 10 -o /dev/null "$BACKUP_PING_URL" \
        || echo "WARNUNG: BACKUP_PING_URL nicht erreichbar"
fi

ls -lh "$BACKUP_DIR" | tail -5
echo "Backup fertig: $LABEL-$STAMP"
