#!/bin/sh
# Render's daily job. Render makes the backups itself. Both run even if one fails, and a failure is reported.
failed=0
python manage.py delete_old_logs || failed=1
python manage.py clearsessions || failed=1
exit $failed
