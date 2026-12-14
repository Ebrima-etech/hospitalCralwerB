#!/bin/sh
# Make one encrypted backup in $BACKUP_DIR and delete those older than KEEP_BACKUP_DAYS.
# It only gets its final name once it is complete, so a half-written file never counts as a backup.
set -eu
dir=${BACKUP_DIR:-/backups}
file="$dir/medid-$(date -u +%Y%m%d-%H%M%S).dump.gpg"
umask 077
rm -f "$dir"/*.part
trap 'rm -f "$dir"/*.part' EXIT
pg_dump --format=custom --no-owner --file="$dir/dump.part" "$DATABASE_URL"
printf %s "$BACKUP_PASSPHRASE" | gpg --batch --yes --quiet --pinentry-mode loopback --passphrase-fd 0 \
    --symmetric --cipher-algo AES256 --output "$file.part" "$dir/dump.part"
rm -f "$dir/dump.part"
mv "$file.part" "$file"
find "$dir" -name 'medid-*.dump.gpg' -mtime +"${KEEP_BACKUP_DAYS:-30}" -delete
echo "Backup made: $file"
