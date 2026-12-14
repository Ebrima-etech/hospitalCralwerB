"""Deciding when two records are the same person (plan v1.1, section 5).

A wrong link is far more dangerous than a missed duplicate, so only very strong
evidence links automatically. Anything else waits for a person.
"""
import re
import unicodedata
from difflib import SequenceMatcher

from django.db.models import Q
from django.utils import timezone

from .logs import audit
from .models import MatchReview, Patient, SourceRecord

Status = MatchReview.Status


def name_key(name):
    plain = unicodedata.normalize('NFKD', name).encode('ascii', 'ignore').decode().lower()
    return ' '.join(sorted(re.findall(r'[a-z]+', plain)))


def phone_key(phone):
    digits = re.sub(r'\D', '', phone)
    return digits[-7:] if len(digits) >= 7 else ''


def similar(a, b):
    a, b = name_key(a), name_key(b)
    return bool(a and b) and SequenceMatcher(None, a, b).ratio() >= 0.85


def same_birth(x, y):
    return bool(x.date_of_birth) and x.date_of_birth == y.date_of_birth


def pair(x, y):
    return (x, y) if x.pk < y.pk else (y, x)


def candidates(full_name, dob, phone, exclude_patient=None):
    """Records with a similar name and the same date of birth or phone."""
    q = Q()
    if dob:
        q |= Q(date_of_birth=dob)
    if phone_key(phone):
        q |= Q(phone_key=phone_key(phone))
    if not q:
        return []
    rows = SourceRecord.objects.filter(q).defer('photo')
    if exclude_patient:
        rows = rows.exclude(patient=exclude_patient)
    return [r for r in rows if similar(r.full_name, full_name)]


def judged_separate(p1, p2):
    return MatchReview.objects.filter(status=Status.SEPARATE).filter(
        Q(a__patient=p1, b__patient=p2) | Q(a__patient=p2, b__patient=p1)).exists()


def link(keep, other, why, user=None, centre=None):
    """Put both patients' records in one group."""
    if keep == other:
        return
    other_id = other.pk
    other.sources.update(patient=keep)
    other.delete()
    audit('linked records', keep.pk, user, centre, f'{why} (was {other_id})')
    MatchReview.objects.filter(status=Status.PENDING, a__patient=keep, b__patient=keep).update(
        status=Status.LINKED, decided_at=timezone.now(), decided_by=user, note='Linked through another match')


def split(record, user, note):
    """Undo a link: give this record its own patient again. Its cards and consents follow it."""
    others = list(record.patient.sources.exclude(pk=record.pk).defer('photo'))
    old = record.patient_id
    record.patient = Patient.objects.create()
    record.save(update_fields=['patient'])
    for other in others:  # remember the decision, so they are never linked automatically again
        a, b = pair(record, other)
        MatchReview.objects.update_or_create(a=a, b=b, defaults=dict(
            reason='Link was undone', status=Status.SEPARATE, decided_by=user, decided_at=timezone.now(), note=note))
    audit('separated records', record.patient_id, user, detail=f'was in {old}: {note}')


def ask(record, other, reason, reopen=False):
    """Put a pair in the review queue, unless someone has already decided."""
    a, b = pair(record, other)
    review, created = MatchReview.objects.get_or_create(a=a, b=b, defaults={'reason': reason})
    if reopen and not created and review.status == Status.LINKED:
        review.status, review.reason, review.decided_by, review.decided_at = Status.PENDING, reason, None, None
        review.save()


def match(record, card=None, details_changed=False):
    """Run after a record is created, or when its identity details change."""
    if details_changed:
        # A link made on the old details may no longer be right.
        for other in record.patient.sources.exclude(pk=record.pk).defer('photo'):
            if not (similar(other.full_name, record.full_name) and same_birth(other, record)):
                ask(record, other, 'Details changed after these records were linked', reopen=True)

    if card and card.source.patient_id != record.patient_id:
        owner = card.source
        # Someone may hold a borrowed card, so the name or date of birth must agree too.
        if (similar(owner.full_name, record.full_name) or same_birth(owner, record)) \
                and not judged_separate(owner.patient, record.patient):
            link(owner.patient, record.patient, 'same medical ID card', centre=record.centre)
            record.refresh_from_db(fields=['patient'])
        else:
            ask(record, owner, 'Same card, but the name and date of birth differ')

    if record.national_id:
        strong, conflict = {}, []
        for other in SourceRecord.objects.filter(national_id=record.national_id).exclude(
                patient=record.patient_id).select_related('patient').defer('photo'):
            exact = name_key(other.full_name) == name_key(record.full_name) and same_birth(other, record)
            if exact and not judged_separate(other.patient, record.patient):
                strong[other.patient_id] = other
            else:
                conflict.append(other)
        if len(strong) == 1 and not conflict:
            other = next(iter(strong.values()))
            link(other.patient, record.patient, 'same national ID, name and date of birth', centre=record.centre)
            record.refresh_from_db(fields=['patient'])
        else:
            for other in strong.values():
                ask(record, other, 'Same national ID number as more than one patient')
            for other in conflict:
                ask(record, other, 'Same national ID number, but the name or date of birth differs')

    for other in candidates(record.full_name, record.date_of_birth, record.phone, record.patient_id):
        same = ['date of birth'] if same_birth(other, record) else []
        if record.phone_key and other.phone_key == record.phone_key:
            same.append('phone')
        ask(record, other, 'Similar name and same ' + ' and '.join(same))
