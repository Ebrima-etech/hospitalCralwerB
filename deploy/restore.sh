#!/bin/sh
# Restore a backup into an EMPTY database: sh deploy/restore.sh FILE DATABASE_URL
set -eu
umask 077
dump=$(mktemp)
trap 'rm -f "$dump"' EXIT
tables=$(psql -At -c "select count(*) from information_schema.tables where table_schema = 'public'" "$2")
if [ "$tables" != 0 ]; then
    echo "That database is not empty. Nothing was changed." >&2
    exit 1
fi
printf %s "$BACKUP_PASSPHRASE" | gpg --batch --yes --quiet --pinentry-mode loopback --passphrase-fd 0 \
    --output "$dump" --decrypt "$1"
pg_restore --no-owner --exit-on-error --single-transaction --dbname="$2" "$dump"
echo "Restored. Patients: $(psql -At -c 'select count(*) from medid_patient' "$2")"
