"""What each viewer sees (plan v1.1, sections 5.2 and 8.2).

The public view is built here from an explicit list. Anything not listed never
leaves the server, so the web page has nothing to hide.
"""
from datetime import timedelta

from django.utils import timezone

from .models import Card, Consent, MedicalEntry
from .photos import data_uri

Kind, Status = MedicalEntry.Kind, MedicalEntry.Status
NOT_CONFIRMED = 'Not confirmed'
ADULT_AGE = 18


def live_entries(**where):
    return list(MedicalEntry.objects.filter(**where).exclude(status=Status.REJECTED)
                .select_related('source__centre').defer('source__photo').order_by('kind', 'value', '-recorded_on'))


def confirmed_blood_type(entries):
    """Only a verified lab result counts, and only if no other lab result disagrees."""
    lab = {e.value for e in entries if e.kind == Kind.BLOOD_TYPE and e.lab_confirmed and e.status == Status.VERIFIED}
    return lab.pop() if len(lab) == 1 else None


def _public_list(entries, kind):
    """One line per item. It counts as verified if any source has verified it."""
    items = {}
    for e in entries:
        if e.kind == kind:
            item = items.setdefault(e.value.lower(), {'name': e.value, 'verified': False})
            item['verified'] |= e.status == Status.VERIFIED
    return sorted(items.values(), key=lambda i: i['name'].lower()) or None


def by_newest(sources):
    return sorted(sources, key=lambda s: s.updated_at, reverse=True)


def public_view(card):
    choices = {**Card.PUBLIC_DEFAULTS, **card.choices}
    sources = by_newest(card.source.patient.sources.all())
    entries = live_entries(source__patient=card.source.patient)
    photo = next((s.photo for s in sources if s.photo), None)
    contacts = next((found for s in sources if (found := list(s.contacts.all()))), [])

    # None always means "Not provided" on the page. It must never read as "none".
    values = {
        'first_name': sources[0].first_name,
        'photo': data_uri(photo),
        'allergies': _public_list(entries, Kind.ALLERGY),
        'blood_type': confirmed_blood_type(entries) or NOT_CONFIRMED,
        'conditions': _public_list(entries, Kind.CONDITION),
        'medications': _public_list(entries, Kind.MEDICATION),
        'emergency_contact': [
            {'name': c.name, 'relationship': c.relationship, 'phone': c.phone} for c in contacts] or None,
    }
    return {
        **{key: value if choices[key] else None for key, value in values.items()},
        'verified': all(s.verified for s in sources),
        'updated_at': sources[0].updated_at,
    }


def age(record, on=None):
    if not record.date_of_birth:
        return None
    on, born = on or timezone.localdate(), record.date_of_birth
    return on.year - born.year - ((on.month, on.day) < (born.month, born.day))


def now_adults(centre):
    """People enrolled as children by someone else, who are now old enough to be asked themselves."""
    # 17 * 365 days only narrows the search. The exact age is checked below.
    old_enough = timezone.localdate() - timedelta(days=17 * 365)
    records = centre.sources.filter(
        date_of_birth__lte=old_enough, pk__in=Consent.objects.filter(kind='enrolment').exclude(
            relationship='self').values('source')).select_related('centre').defer('photo').prefetch_related(
        'consents').order_by('full_name')
    found = []
    for record in records:
        latest = max((c for c in record.consents.all() if c.kind == 'enrolment'), key=lambda c: c.pk)
        if latest.relationship != 'self' and age(record) >= ADULT_AGE > age(
                record, timezone.localdate(latest.given_at)):
            found.append((record, latest))
    return found


def person(record):
    return {'full_name': record.full_name, 'date_of_birth': record.date_of_birth,
            'dob_estimated': record.dob_estimated, 'age': age(record), 'phone': record.phone,
            'national_id': record.national_id, 'address': record.address, 'updated_at': record.updated_at}


def where_from(record):
    if record.kind == 'caravan':
        return f'{record.caravan or "Caravan"} ({record.centre.name})'
    return record.centre.name


def record_out(record):
    return {'id': record.pk, 'kind': record.kind, 'source': where_from(record), 'local_id': record.local_id,
            'verified': record.verified, **person(record)}


def summary(patient):
    """One row in a list of patients."""
    sources = by_newest(patient.sources.all())
    record = sources[0]
    return {'id': patient.pk, 'full_name': record.full_name, 'date_of_birth': record.date_of_birth,
            'dob_estimated': record.dob_estimated, 'age': age(record), 'source': where_from(record),
            'verified': all(s.verified for s in sources)}


def entry_out(e):
    return {'id': e.pk, 'record': e.source_id, 'from_caravan': e.source.kind == 'caravan', 'kind': e.kind,
            'name': e.value, 'icd10': e.icd10, 'lab_confirmed': e.lab_confirmed, 'status': e.status,
            'recorded_on': e.recorded_on, 'source': where_from(e.source)}


def grouped(entries):
    return {key: [entry_out(e) for e in entries if e.kind == kind] for key, kind in (
        ('blood_types', Kind.BLOOD_TYPE), ('allergies', Kind.ALLERGY),
        ('conditions', Kind.CONDITION), ('medications', Kind.MEDICATION))}


def contacts_out(sources):
    return [{'name': c.name, 'relationship': c.relationship, 'phone': c.phone, 'source': where_from(s)}
            for s in sources for c in s.contacts.all()]


def card_out(card):
    return {'id': card.pk, 'active': card.active, 'issued_at': card.issued_at, 'revoked_at': card.revoked_at,
            'choices': {**Card.PUBLIC_DEFAULTS, **Card.PRINT_DEFAULTS, **card.choices}}


def full_view(patient, centre):
    """Everything, for medical staff. Every value keeps its source, date and status."""
    sources = by_newest(patient.sources.select_related('centre'))
    entries = live_entries(source__patient=patient)
    return {
        'id': patient.pk, **person(sources[0]),
        'verified': all(s.verified for s in sources),
        'photo': data_uri(next((s.photo for s in sources if s.photo), None)),
        'blood_type': confirmed_blood_type(entries),
        'blood_conflict': len({e.value for e in entries if e.kind == Kind.BLOOD_TYPE}) > 1,
        **grouped(entries),
        'emergency_contacts': contacts_out(sources),
        'records': [{**record_out(s), 'own_centre': s.centre_id == centre.pk,
                     'flags': [f.message for f in s.flags.all() if not f.resolved]} for s in sources],
        'cards': [card_out(c) for s in sources for c in s.cards.order_by('-id')],
    }
