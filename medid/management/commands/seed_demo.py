"""Fill an empty development database with made-up people: python manage.py seed_demo

Everything goes through the same code a real sync uses. Log in with any username
below and DEMO_PASSWORD. An online database gets a new random password instead, shown
once at the end. These accounts must never exist next to real patients, so the command
refuses to run unless DEBUG is on.
"""
import base64
import io
import random
from datetime import date, timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from PIL import Image, ImageDraw

from medid import intake, matching
from medid.models import Card, Centre, ConditionMapping, MedicalEntry, Patient, SourceRecord, User, hash_token
from medid.views_admin import temporary_password

DEMO_PASSWORD = 'demo-only-9247'
USERS = [
    # username, name, role, centre, caravan
    ('medical', 'Fatou Demo', 'medical', 0, ''),
    ('medical2', 'Lamin Demo', 'medical', 1, ''),
    ('volunteer', 'Awa Demo', 'volunteer', 0, 'River Caravan'),
    ('centreadmin', 'Musa Demo', 'centre_admin', 0, ''),
    ('sysadmin', 'Isatou Demo', 'system_admin', None, ''),
]
FIRST = ['Fatou', 'Lamin', 'Awa', 'Musa', 'Isatou', 'Ousman', 'Mariama', 'Ebou', 'Kumba', 'Modou', 'Binta', 'Alieu']
LAST = ['Testa', 'Sampleh', 'Demowe', 'Mockeh', 'Fakeny', 'Trialy']
CONDITIONS = ['HBP', 'Hypertension', 'Diabetes', 'Asthma', 'Sickle cell', 'Epilepsy']


def portrait(name, rng):
    """A plain coloured square with initials, so no real face is used."""
    image = Image.new('RGB', (320, 320), tuple(rng.randint(40, 130) for _ in range(3)))
    initials = ''.join(w[0] for w in name.split()[:2])
    ImageDraw.Draw(image).text((160, 160), initials, fill='white', font_size=130, anchor='mm')
    out = io.BytesIO()
    image.save(out, 'JPEG')
    return base64.b64encode(out.getvalue()).decode()


class Command(BaseCommand):
    help = 'Create made-up centres, accounts and patients for development.'

    @transaction.atomic  # all of it or nothing
    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError('Demo data is only for development (DEBUG=True).')
        if Centre.objects.exists():
            raise CommandError('The database already has data. Use an empty one.')
        online = settings.DATABASES['default'].get('HOST') not in (None, '', 'localhost', '127.0.0.1')
        password = temporary_password() if online else DEMO_PASSWORD
        rng = random.Random(7)
        centres = []
        for name, region in (('Demo Central Clinic', 'Greater Banjul'), ('Demo Riverside Health Centre', 'North Bank')):
            centre = Centre(name=name, region=region)
            centre.new_api_key()
            centre.save()
            centres.append(centre)
            for local, code in (('hbp', 'I10'), ('hypertension', 'I10'), ('diabetes', 'E11'), ('asthma', 'J45')):
                ConditionMapping.objects.create(centre=centre, local_name=local, icd10=code)
        users = {}
        for username, name, role, centre, caravan in USERS:
            users[username] = User.objects.create_user(
                username, password, full_name=name, role=role, caravan=caravan, must_change_password=False,
                centre=None if centre is None else centres[centre])

        people = []
        for i in range(60):
            name = f'{FIRST[i % 12]} {LAST[i // 12]}'
            people.append(dict(
                full_name=name, date_of_birth=str(date(1950, 1, 1) + timedelta(days=rng.randint(0, 25000))),
                phone=f'000 {1000 + i}{rng.randint(100, 999)}', address=f'{i + 1} Example Street',
                national_id=f'DEMO{i:05d}', photo=portrait(name, rng),
                blood_type={'value': rng.choice(['O+', 'O+', 'O+', 'A+', 'A+', 'B+', 'B+', 'O-', 'AB+']),
                            'lab_confirmed': rng.random() < .8},
                allergies=[{'name': a} for a in rng.sample(['Penicillin', 'Aspirin', 'Peanuts', 'Latex'], rng.choice([0, 0, 1, 2]))],
                conditions=[{'name': c} for c in rng.sample(CONDITIONS, rng.choice([0, 1, 1, 2]))],
                medications=[{'name': m} for m in rng.sample(['Amlodipine 5 mg', 'Metformin 500 mg', 'Salbutamol'], rng.choice([0, 1]))],
                emergency_contacts=[{'name': f'{rng.choice(FIRST)} {LAST[i // 12]}', 'relationship': 'Sibling',
                                     'phone': f'000 {2000 + i}000'}]))
        people[0].update(allergies=[{'name': 'Penicillin'}], blood_type={'value': 'O+', 'lab_confirmed': True},
                         conditions=[{'name': 'Diabetes'}], medications=[{'name': 'Metformin 500 mg'}])
        for i, person in enumerate(people):
            self.sync(centres[i % 2], f'P{i:04d}', person)
        # The same person at both centres with the same ID: linked automatically.
        self.sync(centres[1], 'P9001', {**people[0], 'allergies': [{'name': 'Aspirin'}]})
        # Probably the same person, but no ID number: waits for a human.
        self.sync(centres[1], 'P9002', {**people[2], 'national_id': '', 'full_name': people[2]['full_name'] + 'h'})

        consent = self.consent('Self')
        for i in range(12):
            record = SourceRecord(patient=Patient.objects.create(), centre=centres[0], kind='caravan',
                                  created_by=users['volunteer'], caravan='River Caravan', local_id=f'V-demo-{i}')
            form = intake.PersonIn(data=dict(
                full_name=f'{FIRST[-1 - i]} Caravano', date_of_birth=str(date(1960 + i * 3, 5, 10 + i)),
                dob_estimated=i % 3 == 0, allergies=[{'name': 'Penicillin'}] if i % 4 == 0 else [],
                blood_type={'value': 'O+'}, conditions=[{'name': 'Hypertension'}] if i % 2 else []))
            form.is_valid(raise_exception=True)
            intake.save_person(record, form.validated_data, MedicalEntry.Status.UNVERIFIED)
            intake.save_consent(record, consent, user=users['volunteer'])
            matching.match(record)

        # Fixed card codes, so the emergency view can be opened straight away.
        for code, i, choices in (('demo-card-default', 0, {}), ('demo-card-all', 1, {'conditions': True, 'medications': True}),
                                 ('demo-card-private', 3, {'photo': False, 'allergies': False, 'blood_type': False})):
            Card.objects.create(source=SourceRecord.objects.get(local_id=f'P{i:04d}'), token_hash=hash_token(code),
                                choices={**Card.PUBLIC_DEFAULTS, **Card.PRINT_DEFAULTS, **choices})
        self.stdout.write(self.style.SUCCESS(
            f'Created {Patient.objects.count()} made-up patients. The accounts are at the top of seed_demo.py. '
            f'Password: {password if online else "also there"}. Try {settings.PUBLIC_WEB_URL}/c/demo-card-default'))

    def consent(self, name):
        return dict(given_by=name, relationship='self', wording_version='demo', given_at=timezone.now())

    def sync(self, centre, local_id, person):
        result = intake.process(centre, dict(
            event_id=f'seed-{local_id}', action='upsert', local_id=local_id, version=1, patient=person,
            consent=self.consent(person['full_name'])))
        if result['result'] != 'applied':
            raise CommandError(str(result))
        Centre.objects.filter(pk=centre.pk).update(last_sync_at=timezone.now())
