"""Settings for the Medical ID central API.

Everything secret or environment-specific comes from .env (see .env.example).
Defaults are the safe choice, so a missing variable fails closed.
"""
from pathlib import Path

import dj_database_url
from decouple import Csv, config
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = config('SECRET_KEY')
DEBUG = config('DEBUG', default=False, cast=bool)
ALLOWED_HOSTS = config('ALLOWED_HOSTS', default='localhost,127.0.0.1', cast=Csv())
if render_host := config('RENDER_EXTERNAL_HOSTNAME', default=''):  # set by Render, see RENDER.md
    ALLOWED_HOSTS.append(render_host)

# Django admin is left out on purpose: it would let someone read medical records
# without writing to the access log.
INSTALLED_APPS = [
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'rest_framework',
    'medid',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'medid.middleware.no_store',
]

ROOT_URLCONF = 'config.urls'
WSGI_APPLICATION = 'config.wsgi.application'

DATABASES = {
    'default': dj_database_url.parse(
        config('DATABASE_URL', default=f'sqlite:///{BASE_DIR / "db.sqlite3"}'),
        conn_max_age=600,
        conn_health_checks=True,
    )
}
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

AUTH_USER_MODEL = 'medid.User'
_V = 'django.contrib.auth.password_validation.'
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': _V + 'UserAttributeSimilarityValidator'},
    {'NAME': _V + 'MinimumLengthValidator', 'OPTIONS': {'min_length': 10}},
    {'NAME': _V + 'CommonPasswordValidator'},
    {'NAME': _V + 'NumericPasswordValidator'},
]

REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': ['rest_framework.authentication.SessionAuthentication'],
    'DEFAULT_PERMISSION_CLASSES': ['medid.permissions.Ready'],
    'DEFAULT_RENDERER_CLASSES': ['rest_framework.renderers.JSONRenderer'],
    'DEFAULT_PARSER_CLASSES': ['rest_framework.parsers.JSONParser'],
}

# Rate limits use this cache. The server runs as one process with many threads, so they all
# share it. With more than one process, point it at Redis or each would count separately.
# The default of 300 entries would let an attacker push out other people's counts.
CACHES = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'OPTIONS': {'MAX_ENTRIES': 100_000}}}

# A sync batch may carry photos, so allow more than Django's 2.5 MB default.
DATA_UPLOAD_MAX_MEMORY_SIZE = 8 * 1024 * 1024

# Public address of the web app. Printed inside every QR code.
PUBLIC_WEB_URL = config('PUBLIC_WEB_URL', default='http://localhost:3100').rstrip('/')
CSRF_TRUSTED_ORIGINS = config('CSRF_TRUSTED_ORIGINS', default=PUBLIC_WEB_URL, cast=Csv())
SESSION_COOKIE_NAME = 'medid_session'
CSRF_COOKIE_NAME = 'medid_csrf'
SESSION_COOKIE_AGE = 8 * 60 * 60
SESSION_COOKIE_SAMESITE = CSRF_COOKIE_SAMESITE = 'Lax'
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
HTTPS_ONLY = config('HTTPS_ONLY', default=not DEBUG, cast=bool)
SECURE_SSL_REDIRECT = SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = HTTPS_ONLY
# A host's own health checks may use plain http. A redirect would count as healthy even with
# the database down. This page holds no data.
SECURE_REDIRECT_EXEMPT = [r'^api/v1/health/$']
SECURE_HSTS_SECONDS = 31536000 if HTTPS_ONLY else 0
X_FRAME_OPTIONS = 'DENY'

# Without this, Django hides errors when DEBUG is off.
LOGGING = {
    'version': 1, 'disable_existing_loggers': False,
    'formatters': {'plain': {'format': '{asctime} {levelname} {name}: {message}', 'style': '{'}},
    'handlers': {'console': {'class': 'logging.StreamHandler', 'formatter': 'plain'}},
    'root': {'handlers': ['console'], 'level': 'INFO'},
    'loggers': {'django': {'handlers': ['console'], 'level': 'INFO', 'propagate': False}},
}

LANGUAGE_CODE = 'en-gb'
TIME_ZONE = 'Africa/Banjul'
USE_TZ = True

# --- Medical ID ---------------------------------------------------------------
# Shared with the web server, so it can pass on the real visitor's address.
INTERNAL_KEY = config('INTERNAL_KEY', default='')
# Two-factor login for staff and admins. Only switch off for local development.
REQUIRE_2FA = config('REQUIRE_2FA', default=True, cast=bool)
# How long a card scan or stated reason keeps another centre's record open.
ACCESS_GRANT_MINUTES = 60
# How many days to keep each log. 0 keeps it forever. The legal adviser must confirm the lengths,
# then run "python manage.py delete_old_logs" every day.
KEEP_LOG_DAYS = {name: config(f'KEEP_{name.upper()}_LOG_DAYS', default=0, cast=int)
                 for name in ('scan', 'access', 'audit', 'sync')}
# Patient groups smaller than this are never shown as an exact number.
SMALL_GROUP = 10

# Refuse to start a real server with a development setting. Some of these can't be put right
# later: a wrong PUBLIC_WEB_URL, for example, is printed on every card.
if not DEBUG:
    problems = [message for wrong, message in (
        (len(SECRET_KEY) < 40 or 'change-me' in SECRET_KEY, 'SECRET_KEY must be a random value of at least 40 characters.'),
        (len(INTERNAL_KEY) < 30 or 'change-me' in INTERNAL_KEY, 'INTERNAL_KEY must be a random value of at least 30 characters.'),
        (not PUBLIC_WEB_URL.startswith('https://') or 'localhost' in PUBLIC_WEB_URL,
         'PUBLIC_WEB_URL must be the real https:// address. It is printed on every card.'),
        (not REQUIRE_2FA, 'REQUIRE_2FA must be on.'),
        (not HTTPS_ONLY, 'HTTPS_ONLY must be on.'),
        ('postgresql' not in DATABASES['default']['ENGINE'], 'DATABASE_URL must point to PostgreSQL.'),
    ) if wrong]
    if problems:
        raise ImproperlyConfigured('Not safe to start:\n- ' + '\n- '.join(problems))
