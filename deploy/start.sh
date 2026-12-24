#!/bin/sh
# Bring the database up to date, then start the server. Used by Docker and by Render.
set -e
python manage.py migrate --noinput
# Render's defaults here include an access log, which would record the names staff search for.
unset GUNICORN_CMD_ARGS
# One process with many threads: the rate limits are counted in its memory (see CACHES in settings.py).
exec gunicorn config.wsgi --bind "0.0.0.0:${PORT:-8000}" --workers 1 --threads 16 --timeout 60 --worker-tmp-dir /dev/shm
