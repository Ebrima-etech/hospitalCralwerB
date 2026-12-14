from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import BasePermission

from .models import AccessGrant, Centre, User, hash_token

Role = User.Role


class LoggedIn(BasePermission):
    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated)


class Ready(LoggedIn):
    """Logged in and has replaced the temporary password. The default for every endpoint."""
    roles = None

    def has_permission(self, request, view):
        if not super().has_permission(request, view):
            return False
        user = request.user
        if user.must_change_password:
            raise PermissionDenied('Choose a new password first.')
        if user.role != Role.SYSTEM_ADMIN and not (user.centre and user.centre.active):
            raise PermissionDenied('Your account has no active health centre.')
        return self.roles is None or user.role in self.roles


class IsMedical(Ready):
    roles = [Role.MEDICAL]


class IsVolunteer(Ready):
    roles = [Role.VOLUNTEER]


class CanIssueCards(Ready):
    roles = [Role.MEDICAL, Role.VOLUNTEER]


class IsCentreAdmin(Ready):
    roles = [Role.CENTRE_ADMIN]


class IsSystemAdmin(Ready):
    roles = [Role.SYSTEM_ADMIN]


class IsAnyAdmin(Ready):
    roles = [Role.CENTRE_ADMIN, Role.SYSTEM_ADMIN]


class HasCentreKey(BasePermission):
    """The sync module identifies its centre with 'Authorization: Api-Key ...'."""
    message = 'Unknown or missing API key.'

    def has_permission(self, request, view):
        scheme, _, key = request.headers.get('Authorization', '').partition(' ')
        if scheme.lower() != 'api-key' or not key:
            return False
        request.centre = Centre.objects.filter(api_key_hash=hash_token(key), active=True).first()
        return request.centre is not None


def grant(user, patient):
    AccessGrant.objects.filter(expires_at__lt=timezone.now()).delete()
    AccessGrant.objects.create(
        user=user, patient=patient,
        expires_at=timezone.now() + timedelta(minutes=settings.ACCESS_GRANT_MINUTES))


def can_open(user, patient):
    """Decision D6: own centre's patients, or others after a card scan or a stated reason."""
    return (patient.sources.filter(centre=user.centre).exists()
            or AccessGrant.objects.filter(user=user, patient=patient, expires_at__gt=timezone.now()).exists())
