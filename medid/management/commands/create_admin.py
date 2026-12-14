"""Create the first system admin on a new server: python manage.py create_admin USERNAME "Full Name" """
from django.core.management.base import BaseCommand, CommandError

from medid.logs import audit
from medid.models import User
from medid.views_admin import temporary_password


class Command(BaseCommand):
    help = 'Create a system admin with a temporary password.'

    def add_arguments(self, parser):
        parser.add_argument('username')
        parser.add_argument('full_name')

    def handle(self, username, full_name, **options):
        if User.objects.filter(username=username.strip().lower()).exists():
            raise CommandError('This username is taken.')
        password = temporary_password()
        user = User.objects.create_user(username, password, full_name=full_name, role=User.Role.SYSTEM_ADMIN)
        audit('created account', user.username, detail='system_admin, from the server')
        self.stdout.write(f'Temporary password for {user.username}: {password}')
