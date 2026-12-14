import ipaddress
import secrets

from django.conf import settings
from django.core.cache import cache
from rest_framework.exceptions import Throttled


def check(key, limit):
    """Refuse if this key has already been counted too often."""
    if cache.get(key, 0) >= limit:
        raise Throttled(detail='Too many attempts. Please wait a few minutes and try again.')


def count(key, seconds):
    if not cache.add(key, 1, seconds):
        try:
            cache.incr(key)
        except ValueError:  # it expired in between
            cache.set(key, 1, seconds)


def from_web_server(request):
    """Only our own web server knows INTERNAL_KEY, so only it can report a visitor's address."""
    given = request.headers.get('X-Internal-Key', '')
    return bool(settings.INTERNAL_KEY) and secrets.compare_digest(given.encode(), settings.INTERNAL_KEY.encode())


def network(address):
    """Shorten an address to its network, so a scan log doesn't identify one phone."""
    try:
        ip = ipaddress.ip_address(address.strip())
        ip = getattr(ip, 'ipv4_mapped', None) or ip
        return str(ipaddress.ip_network(f'{ip}/{24 if ip.version == 4 else 48}', strict=False))
    except ValueError:
        return ''


def device(user_agent):
    agent = user_agent.lower()
    for word, name in (('android', 'Android'), ('iphone', 'iPhone'), ('ipad', 'iPad'), ('windows', 'Windows'),
                       ('macintosh', 'Mac'), ('linux', 'Linux')):
        if word in agent:
            return name
    return 'Other'
