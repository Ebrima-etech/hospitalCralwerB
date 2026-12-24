"""Endpoints that work without a staff login: card scans, hospital sync, and logging in."""
import io

import segno
from django.conf import settings
from django.contrib.auth import authenticate, login, logout, password_validation, update_session_auth_hash
from django.core.exceptions import ValidationError as PasswordError
from django.db import connection
from django.middleware.csrf import get_token
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from . import intake, limits, totp
from .logs import audit
from .models import Card, ScanLog, SourceRecord, User, hash_token
from .permissions import HasCentreKey, LoggedIn
from .profile import public_view


def qr_svg(text):
    out = io.BytesIO()
    segno.make(text, error='m').save(out, kind='svg', xmldecl=False, svgclass=None, lineclass=None,
                                     border=4, omitsize=True, light='#fff')
    return out.getvalue().decode()


class Health(APIView):
    """For the server's own checks and for outside monitoring."""
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
        return Response({'status': 'ok'})


class Scan(APIView):
    """The emergency view. Called by the web server when someone opens a card's link."""
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        if not limits.from_web_server(request):
            raise PermissionDenied('Scans go through the website.')
        token = str(request.data.get('token', ''))[:100]
        where = limits.network(str(request.data.get('address', '')))
        device = limits.device(str(request.data.get('device', '')))
        # Many phones share one mobile network address, so ordinary use gets a generous
        # limit. Wrong codes, which only a guesser produces in number, get a strict one.
        all_key, bad_key = f'scan:{where}', f'badscan:{where}'
        limits.check(all_key, 300)
        limits.check(bad_key, 30)
        limits.count(all_key, 600)

        card = Card.objects.select_related('source__patient').filter(token_hash=hash_token(token)).first()
        result = 'unknown' if card is None else 'shown' if card.active else 'revoked'
        ScanLog.objects.create(card_id=card.pk if card else None, result=result, device=device, network=where)
        if result != 'shown':
            limits.count(bad_key, 600)
            raise NotFound('This card is not active.')  # the same answer for revoked and unknown
        return Response(public_view(card))


class SyncEvents(APIView):
    """Where each hospital's sync module pushes its changes."""
    authentication_classes = []
    permission_classes = [HasCentreKey]

    def post(self, request):
        events = request.data.get('events') if isinstance(request.data, dict) else None
        if not isinstance(events, list) or len(events) > 200:
            raise ValidationError({'events': 'Send a list of at most 200 events.'})
        results = [intake.process(request.centre, event) for event in events]
        type(request.centre).objects.filter(pk=request.centre.pk).update(last_sync_at=timezone.now())
        return Response({'results': results})


class SyncVersions(APIView):
    """For the nightly check: the hospital compares these and resends anything missing."""
    authentication_classes = []
    permission_classes = [HasCentreKey]

    def get(self, request):
        records = SourceRecord.objects.filter(centre=request.centre, kind=SourceRecord.Kind.HOSPITAL)
        return Response({'sharing_off': request.centre.sharing_off,
                         'versions': dict(records.values_list('local_id', 'version'))})


def me(user):
    return {'id': user.pk, 'username': user.username, 'full_name': user.full_name, 'role': user.role,
            'centre': user.centre.name if user.centre else None, 'must_change_password': user.must_change_password}


@method_decorator(csrf_protect, name='dispatch')
class Login(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        username = str(request.data.get('username', '')).strip().lower()[:80]
        key = f'login:{hash_token(username)}'
        limits.check(key, 10)
        user = authenticate(request, username=username, password=str(request.data.get('password', '')))
        if user is None:
            limits.count(key, 900)
            raise ValidationError({'detail': 'Wrong username or password.'})
        if not settings.REQUIRE_2FA or user.role == User.Role.VOLUNTEER:
            login(request, user)
            audit('logged in', user.username, user, user.centre)
            return Response({'step': 'done', 'user': me(user)})

        request.session.cycle_key()
        request.session['pending_user'] = user.pk
        if user.totp_confirmed:
            return Response({'step': 'code'})
        # Starting again in the same browser keeps the QR code they may already have scanned. Anyone else
        # gets a new one, so nobody who saw an earlier code can use it once setup is finished.
        shown = request.session.get('setup_shown')
        if user.totp_secret and shown == hash_token(user.totp_secret):
            secret = totp.get_secret(user)
        else:
            secret = totp.new_secret(user)
            request.session['setup_shown'] = hash_token(user.totp_secret)
        return Response({'step': 'setup', 'secret': secret, 'qr': qr_svg(totp.uri(user, secret))})


@method_decorator(csrf_protect, name='dispatch')
class LoginCode(APIView):
    """Second step: the six-digit code from the authenticator app."""
    permission_classes = [AllowAny]

    def post(self, request):
        user = User.objects.filter(pk=request.session.get('pending_user'), is_active=True).first()
        if user is None:
            raise ValidationError({'detail': 'Please log in again.'})
        key = f'code:{user.pk}'
        limits.check(key, 8)
        code = ''.join(str(request.data.get('code', '')).split())
        if not totp.check(user, code):
            limits.count(key, 900)
            if totp.already_used(user, code):
                message = 'That code has already been used. Wait up to 30 seconds for the next one in your app.'
            elif not user.totp_confirmed:
                message = ('That code is not right. If your app has more than one Medical ID entry for this username, '
                           'delete them all and scan the code on this page again.')
            else:
                message = 'That code is not right. Check you are using the entry for this username, or wait for a new code.'
            raise ValidationError({'detail': message})
        del request.session['pending_user']
        request.session.pop('setup_shown', None)
        login(request, user, backend='django.contrib.auth.backends.ModelBackend')
        audit('logged in', user.username, user, user.centre)
        return Response({'step': 'done', 'user': me(user)})


class Session(APIView):
    """Who is logged in. Also hands out the CSRF cookie that every change needs."""
    permission_classes = [AllowAny]

    def get(self, request):
        get_token(request)
        return Response({'user': me(request.user) if request.user.is_authenticated else None})

    def delete(self, request):
        logout(request)
        return Response(status=204)


class Password(APIView):
    permission_classes = [LoggedIn]

    def post(self, request):
        user, new = request.user, str(request.data.get('new', ''))
        key = f'password:{user.pk}'
        limits.check(key, 10)
        if not user.check_password(str(request.data.get('current', ''))):
            limits.count(key, 900)
            raise ValidationError({'detail': 'Your current password is not right.'})
        if user.check_password(new):
            raise ValidationError({'detail': 'Choose a different password from your current one.'})
        try:
            password_validation.validate_password(new, user)
        except PasswordError as error:
            raise ValidationError({'detail': ' '.join(error.messages)})
        user.set_password(new)
        user.must_change_password = False
        user.save(update_fields=['password', 'must_change_password'])
        update_session_auth_hash(request, user)
        audit('changed password', user.username, user, user.centre)
        return Response({'user': me(user)})
