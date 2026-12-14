#!/bin/sh
# Runs forever: the daily jobs, then a day's wait. One failing job doesn't stop the others.
while true; do
    sh deploy/backup.sh || echo "BACKUP FAILED"
    python manage.py delete_old_logs || echo "DELETING OLD LOGS FAILED"
    python manage.py clearsessions || echo "CLEARING OLD LOGINS FAILED"
    sleep 86400
done
