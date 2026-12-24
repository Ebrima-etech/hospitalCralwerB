"""Time-based login codes (RFC 6238), as used by Google Authenticator and similar apps."""
import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

from cryptography.fernet import Fernet
from django.conf import settings

STEP = 30


def _box():
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b'totp:' + settings.SECRET_KEY.encode()).digest()))


def new_secret(user):
    secret = base64.b32encode(secrets.token_bytes(20)).decode()
    user.totp_secret = _box().encrypt(secret.encode()).decode()
    user.save(update_fields=['totp_secret'])
    return secret


def get_secret(user):
    return _box().decrypt(user.totp_secret.encode()).decode()


def code_at(secret, step):
    digest = hmac.new(base64.b32decode(secret), struct.pack('>Q', step), hashlib.sha1).digest()
    offset = digest[-1] & 15
    number = struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return f'{number % 1_000_000:06d}'


def check(user, code):
    """Accepts one step either side for clock drift. A code can't be used twice."""
    if not user.totp_secret:
        return False
    now, secret = int(time.time()) // STEP, get_secret(user)
    for step in (now - 1, now, now + 1):
        if step > user.totp_last_step and hmac.compare_digest(code_at(secret, step).encode(), str(code).encode()):
            # Conditional update, so two requests at once can't both use the code.
            return bool(type(user).objects.filter(pk=user.pk, totp_last_step__lt=step)
                        .update(totp_last_step=step, totp_confirmed=True))
    return False


def already_used(user, code):
    """True for a code that was right but has been used, so the person can be told to wait for the next one."""
    if not user.totp_confirmed or user.totp_last_step < int(time.time()) // STEP - 1:
        return False
    return hmac.compare_digest(code_at(get_secret(user), user.totp_last_step).encode(), str(code).encode())


def uri(user, secret):
    return f'otpauth://totp/{quote("Medical ID:" + user.username)}?secret={secret}&issuer=Medical%20ID'
