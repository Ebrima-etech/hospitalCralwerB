"""Medical staff, volunteers and cards. Opening a record always writes to the access log."""
import secrets

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from . import intake, limits, matching, profile
from .logs import audit, viewed
from .models import (Card, Consent, ErrorFlag, MatchReview, MedicalEntry, Patient, SourceRecord, User, hash_token)
from .permissions import CanIssueCards, IsMedical, IsVolunteer, can_open, grant
from .views_open import qr_svg

Kind, Status = MedicalEntry.Kind, MedicalEntry.Status


def text(request, field, label, limit=300):
    """A short explanation that must be given."""
    value = ' '.join(str(request.data.get(field, '')).split())
    if len(value) < 5:
        raise ValidationError({field: f'{label} (at least 5 characters).'})
    return value[:limit]


def record_for(user, pk, kind=None):
    """A record this member of staff may open."""
    record = get_object_or_404(SourceRecord.objects.select_related('patient', 'centre'), pk=pk)
    if not can_open(user, record.patient):
        raise PermissionDenied('Scan the card or give a reason to open this patient.')
    if kind and record.kind != kind:
        raise ValidationError({'detail': 'Hospital data is corrected in the hospital software. Flag the error instead.'
                               if kind == 'caravan' else 'This entry can be corrected here.'})
    return record


def caravan_record(user, pk):
    """A caravan record waiting on this member of staff's own centre (decision D5)."""
    record = record_for(user, pk, 'caravan')
    if record.centre_id != user.centre_id:
        raise PermissionDenied(f'Only medical staff at {record.centre.name} can do this.')
    return record


# --- Medical staff -------------------------------------------------------------

class Patients(APIView):
    permission_classes = [IsMedical]

    def get(self, request):
        """Search the patients of one's own centre."""
        found = Patient.objects.filter(sources__centre=request.user.centre)
        for word in str(request.query_params.get('q', '')).split()[:6]:
            found = found.filter(Q(sources__full_name__icontains=word) | Q(sources__phone__icontains=word)
                                 | Q(sources__local_id__iexact=word) | Q(sources__national_id__iexact=word))
        found = found.distinct().order_by('-created_at').prefetch_related('sources__centre')[:50]
        viewed(request.user, None, 'searched own centre')
        return Response([profile.summary(p) for p in found])


class FindPatient(APIView):
    """Open a patient of another centre without their card, by stating a reason."""
    permission_classes = [IsMedical]

    class Input(serializers.Serializer):
        full_name = serializers.CharField(max_length=160)
        date_of_birth = serializers.DateField()

    def post(self, request):
        form = self.Input(data=request.data)
        form.is_valid(raise_exception=True)
        reason = text(request, 'reason', 'Say why you need this record')
        key = f'find:{request.user.pk}'
        limits.check(key, 30)
        limits.count(key, 3600)
        name, dob = form.validated_data['full_name'], form.validated_data['date_of_birth']
        records = SourceRecord.objects.filter(date_of_birth=dob).select_related('patient').defer('photo')
        patients = {r.patient for r in records if matching.name_key(r.full_name) == matching.name_key(name)}
        if not patients:
            viewed(request.user, None, 'searched all centres, not found', reason)
        for patient in patients:
            grant(request.user, patient)
            viewed(request.user, patient.pk, 'gave a reason to open', reason)
        return Response([profile.summary(p) for p in patients])


class FindByCard(APIView):
    permission_classes = [IsMedical]

    def post(self, request):
        token = str(request.data.get('code', '')).strip().rstrip('/').rsplit('/', 1)[-1]
        key = f'card:{request.user.pk}'
        limits.check(key, 30)
        card = Card.objects.select_related('source__patient').filter(token_hash=hash_token(token), active=True).first()
        if card is None:
            limits.count(key, 600)
            raise NotFound('This card is not active.')
        patient = card.source.patient
        grant(request.user, patient)
        viewed(request.user, patient.pk, 'scanned card')
        return Response({'id': patient.pk})


class PatientDetail(APIView):
    permission_classes = [IsMedical]

    def get(self, request, pk):
        patient = get_object_or_404(Patient, pk=pk)
        if not can_open(request.user, patient):
            viewed(request.user, patient.pk, 'refused, no reason given')
            raise PermissionDenied('Scan the card or give a reason to open this patient.')
        viewed(request.user, patient.pk)
        return Response(profile.full_view(patient, request.user.centre))


class Queue(APIView):
    """Work waiting for this centre's medical staff."""
    permission_classes = [IsMedical]

    def get(self, request):
        centre = request.user.centre
        waiting = SourceRecord.objects.filter(centre=centre, kind='caravan', verified=False).select_related(
            'centre').defer('photo').order_by('created_at')
        reviews = MatchReview.objects.filter(status='pending').filter(
            Q(a__centre=centre) | Q(b__centre=centre)).select_related('a__centre', 'b__centre').defer(
            'a__photo', 'b__photo').order_by('id')[:50]
        for patient in {r.patient_id for pair in reviews for r in (pair.a, pair.b)}:
            viewed(request.user, patient, 'compared possible duplicates')
        flags = ErrorFlag.objects.filter(source__centre=centre, resolved=False).select_related('source', 'raised_by')
        return Response({
            'unverified': [{'id': r.pk, 'patient': r.patient_id, 'full_name': r.full_name,
                            'source': profile.where_from(r), 'created_at': r.created_at} for r in waiting],
            'reviews': [{'id': m.pk, 'reason': m.reason, 'linked_now': m.a.patient_id == m.b.patient_id,
                         'a': profile.record_out(m.a), 'b': profile.record_out(m.b)} for m in reviews],
            'flags': [{'id': f.pk, 'patient': f.source.patient_id, 'full_name': f.source.full_name,
                       'local_id': f.source.local_id, 'message': f.message, 'raised_by': f.raised_by.full_name}
                      for f in flags],
            'now_adults': [{'id': r.pk, 'patient': r.patient_id, 'full_name': r.full_name, 'kind': r.kind,
                            'local_id': r.local_id, 'given_by': c.given_by, 'relationship': c.relationship}
                           for r, c in profile.now_adults(centre)],
        })


class VerifyRecord(APIView):
    permission_classes = [IsMedical]

    def post(self, request, pk):
        record = caravan_record(request.user, pk)
        record.entries.filter(status=Status.UNVERIFIED).update(status=Status.VERIFIED)
        record.verified, record.verified_by, record.updated_at = True, request.user, timezone.now()
        record.save(update_fields=['verified', 'verified_by', 'updated_at'])
        audit('verified record', record.patient_id, request.user, record.centre)
        return Response(profile.full_view(record.patient, request.user.centre))


class EntryDetail(APIView):
    """Correct, confirm or reject one item a caravan recorded."""
    permission_classes = [IsMedical]

    class Input(serializers.Serializer):
        name = serializers.CharField(max_length=160, required=False)
        status = serializers.ChoiceField([Status.VERIFIED, Status.REJECTED], required=False)
        lab_confirmed = serializers.BooleanField(required=False)

    def patch(self, request, pk):
        entry = get_object_or_404(MedicalEntry, pk=pk)
        record = caravan_record(request.user, entry.source_id)
        form = self.Input(data=request.data, partial=True)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        if entry.kind != Kind.BLOOD_TYPE:
            data.pop('lab_confirmed', None)
        elif data.get('name') and data['name'] not in intake.BLOOD_TYPES:
            raise ValidationError({'name': 'Choose a valid blood type.'})
        if 'name' in data and data['name'] != entry.value:
            entry.value, entry.icd10 = data['name'], ''
            entry.lab_confirmed = False  # a changed blood type needs its own lab result
        entry.lab_confirmed = data.get('lab_confirmed', entry.lab_confirmed)
        # Correcting an item or recording its lab result is itself a verification.
        entry.status = data.get('status', Status.VERIFIED)
        entry.save()
        record.updated_at = timezone.now()
        record.save(update_fields=['updated_at'])
        audit(f'{entry.status} {entry.get_kind_display().lower()}', record.patient_id, request.user, record.centre,
              'changed: ' + ', '.join(sorted(data)))
        return Response(profile.full_view(record.patient, request.user.centre))


class FlagRecord(APIView):
    permission_classes = [IsMedical]

    def post(self, request, pk):
        record = record_for(request.user, pk, 'hospital')
        ErrorFlag.objects.create(source=record, raised_by=request.user,
                                 message=text(request, 'message', 'Say what is wrong'))
        audit('flagged an error', record.patient_id, request.user, record.centre)
        return Response(profile.full_view(record.patient, request.user.centre), status=status.HTTP_201_CREATED)


class RenewConsent(APIView):
    """Someone enrolled as a child is asked for their own consent as an adult (decision D2)."""
    permission_classes = [IsMedical]

    def post(self, request, pk):
        record = caravan_record(request.user, pk)
        consent = intake.ConsentIn(data=request.data)
        consent.is_valid(raise_exception=True)
        intake.save_consent(record, consent.validated_data, user=request.user)
        audit('renewed consent', record.patient_id, request.user, record.centre)
        return Response(status=status.HTTP_204_NO_CONTENT)


class WithdrawRecord(APIView):
    """A caravan patient withdraws consent. Hospital patients do this at their hospital, through the sync."""
    permission_classes = [IsMedical]

    def post(self, request, pk):
        record = caravan_record(request.user, pk)
        audit('consent withdrawn', record.patient_id, request.user, record.centre,
              text(request, 'reason', 'Say who asked and how'))
        intake.remove(record)
        return Response(status=status.HTTP_204_NO_CONTENT)


class DecideReview(APIView):
    permission_classes = [IsMedical]

    @transaction.atomic
    def post(self, request, pk):
        review = get_object_or_404(MatchReview.objects.select_for_update(of=('self',)).select_related(
            'a__patient', 'b__patient'), pk=pk, status='pending')
        user = request.user
        if user.centre_id not in (review.a.centre_id, review.b.centre_id):
            raise PermissionDenied('This belongs to other health centres.')
        decision, note = request.data.get('decision'), text(request, 'note', 'Say how you know')
        together = review.a.patient_id == review.b.patient_id
        if decision == 'linked':
            if not together and matching.judged_separate(review.a.patient, review.b.patient):
                raise ValidationError({'detail': 'Someone already decided that records in these two groups are '
                                                 'different people. Undo the wrong link first.'})
        elif decision != 'separate':
            raise ValidationError({'decision': 'Choose "linked" or "separate".'})
        review.status, review.note, review.decided_by, review.decided_at = decision, note, user, timezone.now()
        review.save()
        if decision == 'linked' and not together:
            matching.link(review.a.patient, review.b.patient, f'review: {note}', user, user.centre)
        elif decision == 'separate' and together:
            matching.split(review.b, user, note)
        else:
            audit(f'decided {decision}', review.a.patient_id, user, user.centre, note)
        return Response({'status': decision})


class SplitRecord(APIView):
    """Undo a wrong link."""
    permission_classes = [IsMedical]

    @transaction.atomic
    def post(self, request, pk):
        record = record_for(request.user, pk)
        if not record.patient.sources.filter(centre=request.user.centre).exists():
            raise PermissionDenied('Only a centre that treats this patient can undo a link.')
        if record.patient.sources.count() < 2:
            raise ValidationError({'detail': 'This record is not linked to another.'})
        matching.split(record, request.user, text(request, 'note', 'Say why they are different people'))
        return Response({'id': record.patient_id})


# --- Cards -----------------------------------------------------------------------

class CardInput(serializers.Serializer):
    choices = serializers.DictField(child=serializers.BooleanField())
    consent = intake.ConsentIn()

    def validate_choices(self, value):
        known = {**Card.PUBLIC_DEFAULTS, **Card.PRINT_DEFAULTS}
        if set(value) - set(known):
            raise serializers.ValidationError('Unknown choice.')
        return {**known, **value}


def card_holder(user, record):
    """Staff act on patients they may open, volunteers only on their own unverified entries."""
    if user.role == User.Role.VOLUNTEER:
        if record.created_by_id != user.pk or record.verified:
            raise PermissionDenied('A health centre now looks after this record.')
    elif not can_open(user, record.patient):
        raise PermissionDenied('Scan the card or give a reason to open this patient.')


class IssueCard(APIView):
    permission_classes = [CanIssueCards]

    @transaction.atomic
    def post(self, request, pk):
        user = request.user
        record = get_object_or_404(SourceRecord.objects.select_related('patient'), pk=pk)
        card_holder(user, record)
        form = CardInput(data=request.data)
        form.is_valid(raise_exception=True)
        choices = form.validated_data['choices']
        intake.save_consent(record, form.validated_data['consent'], Consent.Kind.CARD, choices, user)

        # A volunteer only ever touches and sees their own entry, even if it was linked to others.
        mine = user.role == User.Role.VOLUNTEER
        for old in Card.objects.filter(active=True, **({'source': record} if mine else {'source__patient': record.patient})):
            old.revoke()
        token = secrets.token_urlsafe(32)
        card = Card.objects.create(source=record, token_hash=hash_token(token), choices=choices, issued_by=user)
        audit('issued card', record.patient_id, user, user.centre, f'card {card.pk}')

        entries = profile.live_entries(**({'source': record} if mine else {'source__patient': record.patient}))
        url = f'{settings.PUBLIC_WEB_URL}/c/{token}'
        # The code can't be shown again: only its hash is stored.
        return Response({
            'id': card.pk, 'url': url, 'qr': qr_svg(url), 'issued_at': card.issued_at,
            'first_name': record.first_name, 'photo': profile.data_uri(record.photo),
            'allergies': [{'name': e.value, 'verified': e.status == Status.VERIFIED} for e in entries
                          if e.kind == Kind.ALLERGY] if choices['print_allergies'] else None,
            'blood_type': profile.confirmed_blood_type(entries) if choices['print_blood_type'] else None,
        }, status=status.HTTP_201_CREATED)


class CardDetail(APIView):
    permission_classes = [CanIssueCards]

    def card(self, request, pk):
        card = get_object_or_404(Card.objects.select_related('source__patient'), pk=pk, active=True)
        card_holder(request.user, card.source)
        return card

    def patch(self, request, pk):
        """The patient changes their mind about what the card shows."""
        card = self.card(request, pk)
        form = CardInput(data=request.data)
        form.is_valid(raise_exception=True)
        card.choices = form.validated_data['choices']
        card.save(update_fields=['choices'])
        intake.save_consent(card.source, form.validated_data['consent'], Consent.Kind.CARD, card.choices, request.user)
        audit('changed card choices', card.source.patient_id, request.user, request.user.centre, f'card {card.pk}')
        return Response(profile.card_out(card))

    def delete(self, request, pk):
        card = self.card(request, pk)
        card.revoke()
        audit('revoked card', card.source.patient_id, request.user, request.user.centre, f'card {card.pk}')
        return Response(profile.card_out(card))


# --- Volunteers --------------------------------------------------------------------

class DuplicateCheck(APIView):
    """Says only whether someone like this exists, never who or where."""
    permission_classes = [IsVolunteer]

    def post(self, request):
        key = f'dupcheck:{request.user.pk}'
        limits.check(key, 60)
        limits.count(key, 3600)
        field = serializers.DateField(required=False, allow_null=True)
        dob = field.run_validation(request.data.get('date_of_birth') or None)
        found = matching.candidates(str(request.data.get('full_name', ''))[:160], dob,
                                    str(request.data.get('phone', ''))[:40])
        return Response({'possible_match': bool(found)})


def volunteer_out(record):
    entries = profile.live_entries(source=record)
    return {**profile.record_out(record), 'photo': profile.data_uri(record.photo), **profile.grouped(entries),
            'emergency_contacts': profile.contacts_out([record]),
            'cards': [profile.card_out(c) for c in record.cards.order_by('-id')]}


class VolunteerPeople(APIView):
    permission_classes = [IsVolunteer]

    def get(self, request):
        mine = request.user.entries.select_related('centre').defer('photo').order_by('-created_at')[:200]
        return Response([{'id': r.pk, 'full_name': r.full_name, 'date_of_birth': r.date_of_birth,
                          'verified': r.verified, 'created_at': r.created_at} for r in mine])

    @transaction.atomic
    def post(self, request):
        user, data = request.user, volunteer_data(request)
        consent = intake.ConsentIn(data=request.data.get('consent') or {})
        if not consent.is_valid():
            raise ValidationError({'consent': 'Record the enrolment consent first.'})
        record = SourceRecord(patient=Patient.objects.create(), centre=user.centre, kind='caravan', created_by=user,
                              caravan=user.caravan, local_id=f'V-{secrets.token_hex(6)}')
        intake.save_person(record, data, Status.UNVERIFIED)
        intake.save_consent(record, consent.validated_data, user=user)
        matching.match(record)
        audit('registered person', record.patient_id, user, user.centre)
        return Response(volunteer_out(record), status=status.HTTP_201_CREATED)


def volunteer_data(request):
    form = intake.PersonIn(data=request.data)
    form.is_valid(raise_exception=True)
    data = dict(form.validated_data)
    if data.get('blood_type'):  # only a health centre can confirm a lab result
        data['blood_type'] = {**data['blood_type'], 'lab_confirmed': False}
    return data


class VolunteerPerson(APIView):
    permission_classes = [IsVolunteer]

    def get(self, request, pk):
        record = get_object_or_404(request.user.entries.select_related('centre', 'patient'), pk=pk)
        viewed(request.user, record.patient_id, 'viewed own entry')
        return Response(volunteer_out(record))

    @transaction.atomic
    def put(self, request, pk):
        record = get_object_or_404(request.user.entries.select_related('centre', 'patient'), pk=pk)
        if record.verified or record.entries.exclude(status=Status.UNVERIFIED).exists():
            raise PermissionDenied('A health centre has started checking this record, so it can only be changed there.')
        if intake.save_person(record, volunteer_data(request), Status.UNVERIFIED):
            matching.match(record, details_changed=True)
        audit('updated own entry', record.patient_id, request.user, request.user.centre)
        return Response(volunteer_out(record))
