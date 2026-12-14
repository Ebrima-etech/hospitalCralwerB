#!/bin/sh
set -e
python manage.py migrate --noinput
# One process with many threads: the rate limits are counted in its memory (see CACHES in settings.py).
exec gunicorn config.wsgi --bind 0.0.0.0:8000 --workers 1 --threads 16 --timeout 60 --worker-tmp-dir /dev/shm
