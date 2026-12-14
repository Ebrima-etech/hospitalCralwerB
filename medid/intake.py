"""Putting data into the central database, from the hospital sync and from volunteers."""
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from . import matching, photos
from .logs import audit
from .models import (Card, Centre, ConditionMapping, Consent, EmergencyContact, MedicalEntry, Patient, SourceRecord,
                     SyncEvent, Tombstone, hash_token)

BLOOD_TYPES = ['A+', 'A-', 'B+', 'B-', 'AB+', 'AB-', 'O+', 'O-']
ICD10 = r'^[A-Z]\d[0-9A-Z](\.[0-9A-Z]{1,4})?$'
Kind, Status = MedicalEntry.Kind, MedicalEntry.Status


def not_future(value):
    if value and value > timezone.localdate():
        raise serializers.ValidationError('This date is in the future.')


class BloodTypeIn(serializers.Serializer):
    value = serializers.ChoiceField(BLOOD_TYPES)
    lab_confirmed = serializers.BooleanField(default=False)
    recorded_on = serializers.DateField(required=False, validators=[not_future])


class EntryIn(serializers.Serializer):
    name = serializers.CharField(max_length=160)
    icd10 = serializers.RegexField(ICD10, required=False, allow_blank=True)
    recorded_on = serializers.DateField(required=False, validators=[not_future])


class ContactIn(serializers.Serializer):
    name = serializers.CharField(max_length=120)
    relationship = serializers.CharField(max_length=60)
    phone = serializers.CharField(max_length=40)


class ConsentIn(serializers.Serializer):
    given_by = serializers.CharField(max_length=120)
    relationship = serializers.CharField(max_length=60, default='self')
    wording_version = serializers.CharField(max_length=20)
    given_at = serializers.DateTimeField()

    def validate_given_at(self, value):
        if value > timezone.now() + timedelta(minutes=10):
            raise serializers.ValidationError('This date is in the future.')
        return value


class PersonIn(serializers.Serializer):
    full_name = serializers.CharField(max_length=160)
    first_name = serializers.CharField(max_length=80, required=False, allow_blank=True)
    date_of_birth = serializers.DateField(required=False, allow_null=True, validators=[not_future])
    dob_estimated = serializers.BooleanField(default=False)
    phone = serializers.CharField(max_length=40, required=False, allow_blank=True, default='')
    national_id = serializers.CharField(max_length=40, required=False, allow_blank=True, default='')
    address = serializers.CharField(max_length=240, required=False, allow_blank=True, default='')
    photo = serializers.CharField(required=False, allow_blank=True, default='')
    blood_type = BloodTypeIn(required=False, allow_null=True)
    allergies = EntryIn(many=True, required=False, default=list)
    conditions = EntryIn(many=True, required=False, default=list)
    medications = EntryIn(many=True, required=False, default=list)
    emergency_contacts = ContactIn(many=True, required=False, default=list)
    card_token = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')

    def validate_full_name(self, value):
        if not matching.name_key(value):
            raise serializers.ValidationError('Enter a name.')
        return value


class EventIn(serializers.Serializer):
    event_id = serializers.CharField(max_length=80)
    action = serializers.ChoiceField(['upsert', 'delete', 'merge', 'withdraw'])
    local_id = serializers.CharField(max_length=80)
    version = serializers.IntegerField(min_value=1)
    into = serializers.CharField(max_length=80, required=False)  # merge only: the record that stays
    withdrawn_at = serializers.DateTimeField(required=False)  # withdraw only
    consent = ConsentIn(required=False)
    patient = PersonIn(required=False)

    def validate(self, data):
        if data['action'] == 'upsert' and not (data.get('consent') and data.get('patient')):
            raise serializers.ValidationError('An upsert needs the patient and their enrolment consent.')
        if data['action'] == 'merge' and data.get('into') in (None, data['local_id']):
            raise serializers.ValidationError('A merge needs "into", the record that stays.')
        return data


def save_person(record, data, status):
    """Replace a record's details with the ones given. Returns True if identity details changed."""
    name = ' '.join(data['full_name'].split())
    identity = dict(
        full_name=name, date_of_birth=data.get('date_of_birth'), dob_estimated=data['dob_estimated'],
        phone=data['phone'], phone_key=matching.phone_key(data['phone']),
        national_id=''.join(data['national_id'].split()).upper())
    changed = record.pk is None or any(getattr(record, k) != v for k, v in identity.items())
    for key, value in identity.items():
        setattr(record, key, value)
    record.first_name = data.get('first_name') or name.split()[0]
    record.address = data['address']
    record.photo = photos.clean(data['photo']) if data['photo'] else None
    record.updated_at = timezone.now()
    record.save()

    today = timezone.localdate()
    codes = dict(ConditionMapping.objects.filter(centre=record.centre).values_list('local_name', 'icd10'))
    entries = []
    if blood := data.get('blood_type'):
        entries.append(MedicalEntry(kind=Kind.BLOOD_TYPE, value=blood['value'], lab_confirmed=blood['lab_confirmed'],
                                    recorded_on=blood.get('recorded_on', today)))
    for kind, key in ((Kind.ALLERGY, 'allergies'), (Kind.CONDITION, 'conditions'), (Kind.MEDICATION, 'medications')):
        for item in data[key]:
            code = (item.get('icd10') or codes.get(item['name'].lower(), '')) if kind == Kind.CONDITION else ''
            entries.append(MedicalEntry(kind=kind, value=item['name'], icd10=code,
                                        recorded_on=item.get('recorded_on', today)))
    for entry in entries:
        entry.source, entry.status = record, status
    record.entries.all().delete()
    MedicalEntry.objects.bulk_create(entries)
    record.contacts.all().delete()
    EmergencyContact.objects.bulk_create(EmergencyContact(source=record, **c) for c in data['emergency_contacts'])
    return changed


def save_consent(record, data, kind=Consent.Kind.ENROLMENT, choices=None, user=None):
    """Add a consent, unless it is the one already on file (a sync repeats it every time)."""
    fields = {k: data[k] for k in ('given_by', 'relationship', 'wording_version', 'given_at')}
    fields['choices'] = choices or {}
    latest = record.consents.filter(kind=kind).order_by('-id').first()
    if not latest or any(getattr(latest, k) != v for k, v in fields.items()):
        Consent.objects.create(source=record, kind=kind, recorded_by=user, **fields)


def remove(record):
    """Delete a record with its entries, consents and cards. An empty patient goes too."""
    patient = record.patient
    record.delete()
    if not patient.sources.exists():
        patient.delete()


def apply(centre, event):
    """Apply one change from a hospital. Returns 'applied' or 'stale'."""
    local_id, version, action = event['local_id'], event['version'], event['action']
    # Locking the centre makes its changes run one at a time.
    centre = Centre.objects.select_for_update().get(pk=centre.pk)
    here = SourceRecord.objects.filter(centre=centre, kind=SourceRecord.Kind.HOSPITAL)
    record = here.filter(local_id=local_id).first()
    gone = Tombstone.objects.filter(centre=centre, local_id=local_id).first()
    if version <= max(record.version if record else 0, gone.version if gone else 0):
        return 'stale'

    if action == 'upsert':
        consent, person = event['consent'], dict(event['patient'])
        if gone and gone.consent_withdrawn_at and consent['given_at'] <= gone.consent_withdrawn_at:
            raise ValidationError('This patient withdrew consent. A new consent is needed to enrol them again.')
        for field in centre.sharing_off:  # the sync module should already have left these out
            person[field] = [] if field in ('conditions', 'medications') else ''
        card = None
        if person['card_token']:
            card = Card.objects.filter(token_hash=hash_token(person['card_token']), active=True).first()
        new = record is None
        if new:
            record = SourceRecord(patient=Patient.objects.create(), centre=centre, kind=SourceRecord.Kind.HOSPITAL,
                                  local_id=local_id, verified=True)
        record.version = version
        changed = save_person(record, person, Status.VERIFIED)
        save_consent(record, consent)
        if gone:
            gone.delete()
        record.flags.filter(resolved=False).update(resolved=True)
        if changed or card:
            matching.match(record, card, details_changed=changed and not new)
        audit('synced patient', record.patient_id, centre=centre, detail='created' if new else 'updated')
        return 'applied'

    if action == 'merge':
        target = here.filter(local_id=event['into']).first()
        if target is None:
            raise ValidationError('The record to merge into has not been synced yet.')
        if record:
            # The hospital has confirmed these are one patient, so the cards move across.
            record.cards.update(source=target)
    withdrawn = event.get('withdrawn_at') or timezone.now() if action == 'withdraw' else None
    Tombstone.objects.update_or_create(centre=centre, local_id=local_id, defaults=dict(
        version=version, consent_withdrawn_at=withdrawn or (gone.consent_withdrawn_at if gone else None)))
    if record:
        patient_id = record.patient_id
        remove(record)
        audit({'delete': 'deleted record', 'merge': 'merged record', 'withdraw': 'consent withdrawn'}[action],
              patient_id, centre=centre)
    return 'applied'


def flatten(detail, path=''):
    """Turn nested validation errors into 'field: problem', without repeating the rejected value."""
    if isinstance(detail, dict):
        return '; '.join(filter(None, (
            flatten(v, f'{path}.{k}' if path else k) for k, v in detail.items())))
    if isinstance(detail, list) and not all(isinstance(d, str) for d in detail):
        return '; '.join(filter(None, (flatten(d, f'{path}[{i}]') for i, d in enumerate(detail) if d)))
    items = detail if isinstance(detail, list) else [detail]
    text = ' '.join('This value is not allowed.' if getattr(d, 'code', '') == 'invalid_choice' else str(d)
                    for d in items)
    return f'{path}: {text}' if path and text else text


def process(centre, raw):
    """Handle one event completely or not at all. One bad event never blocks the others."""
    raw = raw if isinstance(raw, dict) else {}
    event_id, local_id = str(raw.get('event_id', ''))[:80], str(raw.get('local_id', ''))[:80]
    done = SyncEvent.objects.filter(centre=centre, event_id=event_id).exclude(result='error')
    if done.exists():
        return {'event_id': event_id, 'result': 'duplicate'}
    try:
        with transaction.atomic():
            form = EventIn(data=raw)
            form.is_valid(raise_exception=True)
            result = apply(centre, form.validated_data)
            SyncEvent.objects.create(centre=centre, event_id=event_id, local_id=local_id, result=result)
        return {'event_id': event_id, 'result': result}
    except ValidationError as error:
        message = flatten(error.detail)[:300]
        SyncEvent.objects.create(centre=centre, event_id=event_id, local_id=local_id, result='error', error=message)
        return {'event_id': event_id, 'result': 'error', 'error': message}
    except IntegrityError:
        if not done.exists():
            raise
        return {'event_id': event_id, 'result': 'duplicate'}  # the same event arrived twice at once


def apply_mapping(centre, local_name, icd10):
    """Use a mapping on conditions that were stored before it existed."""
    return MedicalEntry.objects.filter(
        source__centre=centre, kind=Kind.CONDITION, icd10='', value__iexact=local_name).update(icd10=icd10)


def undo_mapping(mapping):
    """Take a wrong code back off the conditions it was used on."""
    MedicalEntry.objects.filter(source__centre=mapping.centre, kind=Kind.CONDITION, icd10=mapping.icd10,
                                value__iexact=mapping.local_name).update(icd10='')


def unmapped(centre):
    names = MedicalEntry.objects.filter(source__centre=centre, kind=Kind.CONDITION, icd10='').exclude(
        status=Status.REJECTED).values_list('value', flat=True)
    return sorted({name.lower() for name in names})
