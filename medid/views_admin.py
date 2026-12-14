"""Centre admins and system admins. None of these endpoints return a medical record."""
import secrets
from collections import Counter, defaultdict
from datetime import timedelta

from django.conf import settings
from django.db.models import Count
from django.db.models.functions import TruncDate
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from . import intake, profile
from .logs import audit
from .models import (AccessLog, AuditLog, Card, Centre, ConditionMapping, ErrorFlag, MatchReview, MedicalEntry, Patient,
                     ScanLog, SourceRecord, SyncEvent, User)
from .permissions import IsAnyAdmin, IsCentreAdmin, IsSystemAdmin

Role = User.Role


# --- Centre admin ------------------------------------------------------------------

def centre_out(centre):
    errors = SyncEvent.objects.filter(centre=centre, result='error').order_by('-id')[:10]
    return {
        'name': centre.name, 'region': centre.region, 'last_sync_at': centre.last_sync_at,
        'sharing': {field: field not in centre.sharing_off for field in Centre.SHARING},
        'mappings': list(centre.mappings.order_by('local_name').values('id', 'local_name', 'icd10')),
        'unmapped': intake.unmapped(centre),
        'sync_errors': [{'local_id': e.local_id, 'error': e.error, 'at': e.at} for e in errors],
    }


class MyCentre(APIView):
    permission_classes = [IsCentreAdmin]

    def get(self, request):
        return Response(centre_out(request.user.centre))

    def patch(self, request):
        centre, sharing = request.user.centre, request.data.get('sharing')
        if not isinstance(sharing, dict) or set(sharing) - set(Centre.SHARING):
            raise ValidationError({'sharing': 'Unknown setting.'})
        off = set(centre.sharing_off)
        for field, on in sharing.items():
            (off.discard if on is True else off.add)(field)
        newly_off = off - set(centre.sharing_off)
        centre.sharing_off = sorted(off)
        centre.save(update_fields=['sharing_off'])
        # Switching a field off also removes what was already shared, not just future data.
        records = SourceRecord.objects.filter(centre=centre, kind='hospital')
        for field in newly_off:
            if field in ('conditions', 'medications'):
                MedicalEntry.objects.filter(source__in=records, kind=field[:-1]).delete()
            else:
                empty = {'photo': None} if field == 'photo' else {field: ''}
                records.update(**empty, **({'phone_key': ''} if field == 'phone' else {}))
        audit('changed sharing', centre.name, request.user, centre, 'off: ' + (', '.join(centre.sharing_off) or 'none'))
        return Response(centre_out(centre))


class Mappings(APIView):
    permission_classes = [IsCentreAdmin]

    class Input(serializers.Serializer):
        local_name = serializers.CharField(max_length=160)
        icd10 = serializers.RegexField(intake.ICD10, error_messages={'invalid': 'Enter an ICD-10 code such as I10.'})

    def post(self, request):
        centre, form = request.user.centre, self.Input(data=request.data)
        form.is_valid(raise_exception=True)
        name, code = form.validated_data['local_name'].lower(), form.validated_data['icd10']
        if old := centre.mappings.filter(local_name=name).first():
            intake.undo_mapping(old)
        ConditionMapping.objects.update_or_create(centre=centre, local_name=name, defaults={'icd10': code})
        intake.apply_mapping(centre, name, code)
        audit('mapped condition', name, request.user, centre, code)
        return Response(centre_out(centre))

    def delete(self, request, pk):
        mapping = get_object_or_404(request.user.centre.mappings, pk=pk)
        audit('removed mapping', mapping.local_name, request.user, request.user.centre, mapping.icd10)
        intake.undo_mapping(mapping)
        mapping.delete()
        return Response(centre_out(request.user.centre))


class EmergencyAccess(APIView):
    """Times this centre's staff opened someone else's patient by giving a reason (plan v1.1, section 7).

    The admin judges the reason. They get a reference for the patient, never a name or record.
    """
    permission_classes = [IsCentreAdmin]

    def rows(self, request):
        return AccessLog.objects.filter(user__centre=request.user.centre).exclude(reason='')

    def get(self, request):
        fields = ('id', 'at', 'user__full_name', 'patient_id', 'action', 'reason', 'review',
                  'reviewed_by__full_name', 'reviewed_at')
        rows = self.rows(request)
        return Response({'waiting': list(rows.filter(review='').order_by('id').values(*fields)[:200]),
                         'done': list(rows.exclude(review='').order_by('-reviewed_at').values(*fields)[:50])})

    def post(self, request, pk):
        row = get_object_or_404(self.rows(request), pk=pk, review='')
        if request.data.get('review') not in ('fine', 'concern'):
            raise ValidationError({'review': 'Choose "fine" or "concern".'})
        row.review, row.reviewed_by, row.reviewed_at = request.data['review'], request.user, timezone.now()
        row.save(update_fields=['review', 'reviewed_by', 'reviewed_at'])
        audit(f'checked access: {row.review}', row.user.username, request.user, request.user.centre, f'entry {row.pk}')
        return self.get(request)


# --- Accounts ------------------------------------------------------------------------

def temporary_password():
    return '-'.join(secrets.token_hex(2) for _ in range(4))


class UserSerializer(serializers.ModelSerializer):
    centre_name = serializers.CharField(source='centre.name', read_only=True, default=None)

    class Meta:
        model = User
        fields = ['id', 'username', 'full_name', 'role', 'centre', 'centre_name', 'caravan', 'is_active',
                  'totp_confirmed', 'last_login']
        read_only_fields = ['is_active', 'totp_confirmed', 'last_login']
        extra_kwargs = {'username': {'validators': []}}  # validate_username gives a clearer message

    def validate_username(self, value):
        value = value.strip().lower()
        if User.objects.filter(username=value).exists():
            raise serializers.ValidationError('This username is taken.')
        return value

    def validate(self, data):
        admin = self.context['request'].user
        if admin.role == Role.CENTRE_ADMIN:
            data['centre'] = admin.centre
            if data['role'] not in (Role.MEDICAL, Role.VOLUNTEER):
                raise serializers.ValidationError({'role': 'Only a system admin can create admin accounts.'})
        if data['role'] == Role.SYSTEM_ADMIN:
            data['centre'] = None
        elif not data.get('centre'):
            raise serializers.ValidationError({'centre': 'Choose a health centre.'})
        return data


def managed_users(admin):
    if admin.role == Role.SYSTEM_ADMIN:
        return User.objects.all()
    return User.objects.filter(centre=admin.centre, role__in=[Role.MEDICAL, Role.VOLUNTEER])


class Users(APIView):
    permission_classes = [IsAnyAdmin]

    def get(self, request):
        users = managed_users(request.user).select_related('centre').order_by('full_name')
        return Response(UserSerializer(users, many=True).data)

    def post(self, request):
        form = UserSerializer(data=request.data, context={'request': request})
        form.is_valid(raise_exception=True)
        password = temporary_password()
        user = User.objects.create_user(password=password, **form.validated_data)
        audit('created account', user.username, request.user, user.centre, user.role)
        return Response({**UserSerializer(user).data, 'temporary_password': password}, status=status.HTTP_201_CREATED)


class UserDetail(APIView):
    permission_classes = [IsAnyAdmin]

    def patch(self, request, pk):
        user = get_object_or_404(managed_users(request.user), pk=pk)
        if user == request.user:
            raise ValidationError({'detail': 'Ask another admin to change your own account.'})
        action, extra = request.data.get('action'), {}
        if action in ('close', 'reopen'):
            user.is_active = action == 'reopen'
        elif action == 'reset_password':
            extra['temporary_password'] = temporary_password()
            user.set_password(extra['temporary_password'])
            user.must_change_password = True
        elif action == 'reset_2fa':
            user.totp_secret, user.totp_confirmed = '', False
        else:
            raise ValidationError({'action': 'Unknown action.'})
        user.save()
        audit(f'account: {action}', user.username, request.user, user.centre)
        return Response({**UserSerializer(user).data, **extra})


# --- System admin ----------------------------------------------------------------------

class Centres(APIView):
    permission_classes = [IsSystemAdmin]

    class Input(serializers.ModelSerializer):
        class Meta:
            model = Centre
            fields = ['name', 'region']

    def get(self, request):
        return Response(list(Centre.objects.order_by('name').values('id', 'name', 'region', 'active', 'last_sync_at')))

    def post(self, request):
        form = self.Input(data=request.data)
        form.is_valid(raise_exception=True)
        centre = Centre(**form.validated_data)
        key = centre.new_api_key()
        centre.save()
        audit('created centre', centre.name, request.user, centre)
        return Response({'id': centre.pk, 'name': centre.name, 'api_key': key}, status=status.HTTP_201_CREATED)


class CentreDetail(APIView):
    permission_classes = [IsSystemAdmin]

    def patch(self, request, pk):
        centre, action, extra = get_object_or_404(Centre, pk=pk), request.data.get('action'), {}
        if action == 'new_key':  # the old key stops working at once
            extra['api_key'] = centre.new_api_key()
        elif action in ('close', 'reopen'):
            centre.active = action == 'reopen'
        else:
            raise ValidationError({'action': 'Unknown action.'})
        centre.save(update_fields=['api_key_hash', 'active'])
        audit(f'centre: {action}', centre.name, request.user, centre)
        return Response({'id': centre.pk, 'name': centre.name, 'active': centre.active, **extra})


class Logs(APIView):
    permission_classes = [IsSystemAdmin]

    def get(self, request):
        kind = request.query_params.get('kind', 'access')
        if kind == 'scan':
            rows = ScanLog.objects.order_by('-id').values('at', 'card_id', 'result', 'device', 'network')
        elif kind == 'audit':
            rows = AuditLog.objects.order_by('-id').values(
                'at', 'user__username', 'centre__name', 'action', 'target', 'detail')
        else:
            rows = AccessLog.objects.order_by('-id').values('at', 'user__username', 'patient_id', 'action', 'reason')
        return Response(list(rows[:200]))


def hide_small(counts):
    """Show groups of fewer than 10 people as "under 10".

    If only one group is hidden, its size could be worked out from the total, so the
    next smallest is hidden too.
    """
    limit = settings.SMALL_GROUP
    rows = sorted(((name, n) for name, n in counts.items() if n), key=lambda r: (-r[1], r[0]))
    small = [name for name, n in rows if n < limit]
    also = rows[-2][0] if len(small) == 1 and len(rows) > 1 else None
    return [{'name': name, 'count': None if name in small or name == also else n,
             'label': f'under {limit}' if name in small else 'not shown' if name == also else str(n)}
            for name, n in rows]


class Stats(APIView):
    """Totals only (plan v1.1, section 10)."""
    permission_classes = [IsSystemAdmin]

    def get(self, request):
        def patients(**where):
            return SourceRecord.objects.filter(**where)

        by_centre = {r['centre__name']: r['n'] for r in
                     patients().values('centre__name').annotate(n=Count('patient', distinct=True))}
        by_source = {SourceRecord.Kind(r['kind']).label: r['n'] for r in
                     patients().values('kind').annotate(n=Count('patient', distinct=True))}
        coverage = {f'{r["caravan"] or "Unnamed caravan"} ({r["centre__region"]})': r['n'] for r in
                    patients(kind='caravan').values('caravan', 'centre__region').annotate(
                        n=Count('patient', distinct=True))}

        regions = defaultdict(dict)
        conditions = MedicalEntry.objects.filter(kind='condition').exclude(icd10='').exclude(status='rejected')
        for r in conditions.values('source__centre__region', 'icd10').annotate(
                n=Count('source__patient', distinct=True)):
            regions[r['source__centre__region']][r['icd10']] = r['n']

        lab = defaultdict(list)
        for e in MedicalEntry.objects.filter(kind='blood_type', lab_confirmed=True, status='verified').select_related(
                'source').only('kind', 'value', 'lab_confirmed', 'status', 'source__patient_id'):
            lab[e.source.patient_id].append(e)
        blood = Counter(filter(None, map(profile.confirmed_blood_type, lab.values())))

        since = timezone.localdate() - timedelta(days=13)
        scans = {}
        for r in ScanLog.objects.filter(at__date__gte=since).annotate(day=TruncDate('at')).values(
                'day', 'result').annotate(n=Count('id')):
            scans.setdefault(r['day'], Counter())['shown' if r['result'] == 'shown' else 'failed'] += r['n']
        days = [since + timedelta(days=i) for i in range(14)]

        day_ago = timezone.now() - timedelta(days=1)
        failures = dict(SyncEvent.objects.filter(result='error', at__gte=day_ago).values_list(
            'centre').annotate(Count('id')))
        return Response({
            'patients': Patient.objects.count(),
            'by_centre': hide_small(by_centre), 'by_source': hide_small(by_source), 'coverage': hide_small(coverage),
            'conditions': [{'region': k, 'rows': hide_small(v)} for k, v in sorted(regions.items())],
            'blood_types': hide_small(blood),
            'cards': {'active': Card.objects.filter(active=True).count(),
                      'revoked': Card.objects.filter(active=False).count()},
            'scans': [{'day': d, 'shown': scans.get(d, {}).get('shown', 0), 'failed': scans.get(d, {}).get('failed', 0)}
                      for d in days],
            'sync': [{'centre': c.name, 'active': c.active, 'last_sync_at': c.last_sync_at,
                      'errors': failures.get(c.pk, 0)} for c in Centre.objects.order_by('name')],
            'waiting': {
                'unverified': SourceRecord.objects.filter(verified=False).count(),
                'reviews': MatchReview.objects.filter(status='pending').count(),
                'flags': ErrorFlag.objects.filter(resolved=False).count(),
                'unmapped': sum(len(intake.unmapped(c)) for c in Centre.objects.all()),
            },
        })
