#!/bin/sh
# Write deploy/.env with new random secrets: sh setup.sh medid.example.org
set -eu
cd "$(dirname "$0")"
domain=${1:?Give the domain name, for example: sh setup.sh medid.example.org}
case $domain in
    *://* | */* | localhost*) echo "Give only the domain name, without https:// or a path." >&2; exit 1 ;;
esac
if [ -e .env ]; then
    echo ".env already exists, so nothing was changed. Its secrets must not be replaced." >&2
    exit 1
fi
umask 077
cat > .env <<END
# The domain is printed on every card, so it can't change later.
DOMAIN=$domain

# Keep a copy of this file somewhere safe, away from the server. Without SECRET_KEY everyone
# must set up their authenticator app again. Without BACKUP_PASSPHRASE no backup can be opened.
SECRET_KEY=$(openssl rand -hex 32)
INTERNAL_KEY=$(openssl rand -hex 32)
DB_PASSWORD=$(openssl rand -hex 24)
BACKUP_PASSPHRASE=$(openssl rand -hex 24)

# Days to keep things. 0 keeps a log forever, until the legal adviser confirms the periods.
KEEP_BACKUP_DAYS=30
KEEP_SCAN_LOG_DAYS=0
KEEP_ACCESS_LOG_DAYS=0
KEEP_AUDIT_LOG_DAYS=0
KEEP_SYNC_LOG_DAYS=0
END
echo "Wrote $(pwd)/.env for $domain."
