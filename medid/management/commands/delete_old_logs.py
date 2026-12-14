"""Delete log entries past their retention period (plan v1.1, section 11). Run it once a day.

The periods are the KEEP_..._LOG_DAYS settings. Patient records are never touched here.
"""
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from medid.logs import audit
from medid.models import AccessLog, AuditLog, ScanLog, SyncEvent

# Old sync entries can go: record versions still stop an old change from being applied again.
LOGS = {'scan': ScanLog, 'access': AccessLog, 'audit': AuditLog, 'sync': SyncEvent}


class Command(BaseCommand):
    help = 'Delete log entries older than the periods in KEEP_..._LOG_DAYS.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Only say what would be deleted.')

    def handle(self, dry_run, **options):
        if any(days < 0 for days in settings.KEEP_LOG_DAYS.values()):
            raise CommandError('KEEP_..._LOG_DAYS cannot be negative.')
        for name, model in LOGS.items():
            days = settings.KEEP_LOG_DAYS[name]
            if not days:
                self.stdout.write(f'{name}: kept forever')
                continue
            old = model.objects.filter(at__lt=timezone.now() - timedelta(days=days))
            count = old.count() if dry_run else old.delete()[0]
            if count and not dry_run:
                audit('deleted old logs', name, detail=f'{count} older than {days} days')
            self.stdout.write(f'{name}: {count} older than {days} days{" would be" if dry_run else ""} deleted')
