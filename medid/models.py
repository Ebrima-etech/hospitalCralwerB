"""Data model (plan v1.1, section 6).

The key idea: a Patient holds no data of its own. Each centre's or caravan's data
lives in its own SourceRecord, and a Patient is a group of SourceRecords. Linking
two records puts them in one group, and undoing a wrong link moves one back out
without losing anything.
"""
import hashlib
import secrets
import uuid

from django.contrib.auth.models import AbstractBaseUser, BaseUserManager
from django.db import models
from django.utils import timezone


def hash_token(token):
    """Card tokens and API keys are long and random, so a plain SHA-256 is enough."""
    return hashlib.sha256(token.encode()).hexdigest()


class Centre(models.Model):
    # Data a centre may switch off. Everything else in a record is always needed.
    SHARING = ['photo', 'address', 'phone', 'national_id', 'conditions', 'medications']

    name = models.CharField(max_length=120, unique=True)
    region = models.CharField(max_length=80)
    active = models.BooleanField(default=True)
    api_key_hash = models.CharField(max_length=64, blank=True, db_index=True)
    sharing_off = models.JSONField(default=list, blank=True)
    last_sync_at = models.DateTimeField(null=True, blank=True)

    def new_api_key(self):
        key = 'mid_' + secrets.token_urlsafe(32)
        self.api_key_hash = hash_token(key)
        return key

    def __str__(self):
        return self.name


class ConditionMapping(models.Model):
    """Turns a centre's local condition name into an ICD-10 code."""
    centre = models.ForeignKey(Centre, models.CASCADE, related_name='mappings')
    local_name = models.CharField(max_length=160)  # stored lower-case
    icd10 = models.CharField(max_length=10)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['centre', 'local_name'], name='one_code_per_name')]


class UserManager(BaseUserManager):
    def create_user(self, username, password=None, **extra):
        user = self.model(username=username.strip().lower(), **extra)
        user.set_password(password)
        user.save()
        return user


class User(AbstractBaseUser):
    class Role(models.TextChoices):
        VOLUNTEER = 'volunteer', 'Volunteer'
        MEDICAL = 'medical', 'Medical staff'
        CENTRE_ADMIN = 'centre_admin', 'Centre admin'
        SYSTEM_ADMIN = 'system_admin', 'System admin'

    username = models.CharField(max_length=80, unique=True)
    full_name = models.CharField(max_length=120)
    role = models.CharField(max_length=20, choices=Role.choices)
    # A volunteer's centre is the one whose medical staff verify their entries.
    centre = models.ForeignKey(Centre, models.PROTECT, null=True, blank=True, related_name='users')
    caravan = models.CharField(max_length=80, blank=True)
    is_active = models.BooleanField(default=True)
    must_change_password = models.BooleanField(default=True)
    totp_secret = models.TextField(blank=True)  # encrypted, see totp.py
    totp_confirmed = models.BooleanField(default=False)
    totp_last_step = models.BigIntegerField(default=0)

    USERNAME_FIELD = 'username'
    objects = UserManager()


class Patient(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)


class SourceRecord(models.Model):
    class Kind(models.TextChoices):
        HOSPITAL = 'hospital', 'Hospital'
        CARAVAN = 'caravan', 'Caravan'

    patient = models.ForeignKey(Patient, models.PROTECT, related_name='sources')
    kind = models.CharField(max_length=10, choices=Kind.choices)
    centre = models.ForeignKey(Centre, models.PROTECT, related_name='sources')
    local_id = models.CharField(max_length=80)
    version = models.BigIntegerField(default=1)
    verified = models.BooleanField(default=False)
    verified_by = models.ForeignKey(User, models.PROTECT, null=True, related_name='+')
    created_by = models.ForeignKey(User, models.PROTECT, null=True, related_name='entries')
    caravan = models.CharField(max_length=80, blank=True)

    first_name = models.CharField(max_length=80)
    full_name = models.CharField(max_length=160, db_index=True)
    date_of_birth = models.DateField(null=True, blank=True, db_index=True)
    dob_estimated = models.BooleanField(default=False)
    phone = models.CharField(max_length=40, blank=True)
    phone_key = models.CharField(max_length=10, blank=True, db_index=True)  # last 7 digits, for matching
    national_id = models.CharField(max_length=40, blank=True, db_index=True)
    address = models.CharField(max_length=240, blank=True)
    photo = models.BinaryField(null=True, blank=True)  # small re-encoded JPEG

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['centre', 'kind', 'local_id'], name='one_record_per_local_id')]


class MedicalEntry(models.Model):
    class Kind(models.TextChoices):
        BLOOD_TYPE = 'blood_type', 'Blood type'
        ALLERGY = 'allergy', 'Allergy'
        CONDITION = 'condition', 'Condition'
        MEDICATION = 'medication', 'Medication'

    class Status(models.TextChoices):
        UNVERIFIED = 'unverified', 'Unverified'
        VERIFIED = 'verified', 'Verified'
        REJECTED = 'rejected', 'Rejected'

    source = models.ForeignKey(SourceRecord, models.CASCADE, related_name='entries')
    kind = models.CharField(max_length=12, choices=Kind.choices)
    value = models.CharField(max_length=160)  # original wording, never replaced by the code
    icd10 = models.CharField(max_length=10, blank=True)
    lab_confirmed = models.BooleanField(default=False)  # blood type only
    status = models.CharField(max_length=10, choices=Status.choices)
    recorded_on = models.DateField()


class EmergencyContact(models.Model):
    source = models.ForeignKey(SourceRecord, models.CASCADE, related_name='contacts')
    name = models.CharField(max_length=120)
    relationship = models.CharField(max_length=60)
    phone = models.CharField(max_length=40)


class Consent(models.Model):
    """A row per decision. Earlier rows are kept, so the history can be shown."""
    class Kind(models.TextChoices):
        ENROLMENT = 'enrolment', 'Enrolment'
        CARD = 'card', 'Card choices'

    source = models.ForeignKey(SourceRecord, models.CASCADE, related_name='consents')
    kind = models.CharField(max_length=10, choices=Kind.choices)
    choices = models.JSONField(default=dict)
    given_by = models.CharField(max_length=120)
    relationship = models.CharField(max_length=60, default='self')
    wording_version = models.CharField(max_length=20)
    given_at = models.DateTimeField()
    recorded_by = models.ForeignKey(User, models.PROTECT, null=True, related_name='+')


class Card(models.Model):
    # What a patient can choose to show publicly, and what is on unless they say otherwise.
    PUBLIC_DEFAULTS = {
        'photo': True, 'first_name': True, 'allergies': True, 'blood_type': True,
        'emergency_contact': True, 'conditions': False, 'medications': False,
    }
    PRINT_DEFAULTS = {'print_allergies': False, 'print_blood_type': False}

    # Tied to the record it was issued on, so it follows that record if a link is undone.
    source = models.ForeignKey(SourceRecord, models.CASCADE, related_name='cards')
    token_hash = models.CharField(max_length=64, unique=True)
    choices = models.JSONField()
    active = models.BooleanField(default=True)
    issued_at = models.DateTimeField(auto_now_add=True)
    issued_by = models.ForeignKey(User, models.PROTECT, null=True, related_name='+')
    revoked_at = models.DateTimeField(null=True)

    def revoke(self):
        self.active = False
        self.revoked_at = timezone.now()
        self.save(update_fields=['active', 'revoked_at'])


class MatchReview(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Waiting'
        LINKED = 'linked', 'Same person'
        SEPARATE = 'separate', 'Different people'

    # a has the lower id, so each pair exists once.
    a = models.ForeignKey(SourceRecord, models.CASCADE, related_name='+')
    b = models.ForeignKey(SourceRecord, models.CASCADE, related_name='+')
    reason = models.CharField(max_length=200)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    decided_by = models.ForeignKey(User, models.PROTECT, null=True, related_name='+')
    decided_at = models.DateTimeField(null=True)
    note = models.CharField(max_length=300, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['a', 'b'], name='one_review_per_pair')]


class ErrorFlag(models.Model):
    """Staff can't change hospital data here, so they flag it and the hospital fixes it."""
    source = models.ForeignKey(SourceRecord, models.CASCADE, related_name='flags')
    message = models.CharField(max_length=300)
    raised_by = models.ForeignKey(User, models.PROTECT, related_name='+')
    raised_at = models.DateTimeField(auto_now_add=True)
    resolved = models.BooleanField(default=False)


class SyncEvent(models.Model):
    """One row per processed or failed change. Never holds medical data."""
    centre = models.ForeignKey(Centre, models.CASCADE, related_name='events')
    event_id = models.CharField(max_length=80)
    local_id = models.CharField(max_length=80, blank=True)
    result = models.CharField(max_length=10)  # applied, stale or error
    error = models.CharField(max_length=300, blank=True)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=['centre', 'event_id'], condition=~models.Q(result='error'), name='process_event_once')]


class Tombstone(models.Model):
    """Remembers that a record was removed, so a late older change can't bring it back."""
    centre = models.ForeignKey(Centre, models.CASCADE)
    local_id = models.CharField(max_length=80)
    version = models.BigIntegerField()
    consent_withdrawn_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['centre', 'local_id'], name='one_tombstone')]


# The logs store plain ids instead of foreign keys, so they outlive deleted records.

class ScanLog(models.Model):
    card_id = models.BigIntegerField(null=True, db_index=True)
    result = models.CharField(max_length=10)  # shown, revoked or unknown
    device = models.CharField(max_length=20, blank=True)
    network = models.CharField(max_length=45, blank=True)  # shortened address, not the full one
    at = models.DateTimeField(auto_now_add=True, db_index=True)


class AccessLog(models.Model):
    user = models.ForeignKey(User, models.PROTECT, related_name='+')
    patient_id = models.UUIDField(null=True, db_index=True)
    action = models.CharField(max_length=40)
    reason = models.CharField(max_length=300, blank=True)
    at = models.DateTimeField(auto_now_add=True, db_index=True)
    # Only for views that needed a reason: the person's own centre checks them.
    review = models.CharField(max_length=10, blank=True)  # fine or concern
    reviewed_by = models.ForeignKey(User, models.PROTECT, null=True, related_name='+')
    reviewed_at = models.DateTimeField(null=True)


class AuditLog(models.Model):
    user = models.ForeignKey(User, models.PROTECT, null=True, related_name='+')
    centre = models.ForeignKey(Centre, models.PROTECT, null=True, related_name='+')
    action = models.CharField(max_length=60)
    target = models.CharField(max_length=80)
    detail = models.CharField(max_length=300, blank=True)
    at = models.DateTimeField(auto_now_add=True, db_index=True)


class AccessGrant(models.Model):
    """Lets one person open one patient from another centre for a short time."""
    user = models.ForeignKey(User, models.CASCADE, related_name='+')
    patient = models.ForeignKey(Patient, models.CASCADE, related_name='+')
    expires_at = models.DateTimeField()
