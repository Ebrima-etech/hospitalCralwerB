from .models import AccessLog, AuditLog


def viewed(user, patient_id, action='viewed record', reason=''):
    AccessLog.objects.create(user=user, patient_id=patient_id, action=action, reason=reason[:300])


def audit(action, target, user=None, centre=None, detail=''):
    """Say what happened, never the medical value itself: logs are kept longer than records."""
    AuditLog.objects.create(user=user, centre=centre, action=action, target=str(target)[:80], detail=detail[:300])
