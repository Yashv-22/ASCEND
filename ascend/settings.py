import os
from pathlib import Path
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured
from django.core.management.utils import get_random_secret_key

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("ASCEND_DATA_DIR", BASE_DIR / "data")).resolve()
_skip_data_directory_creation = os.environ.get("ASCEND_SKIP_DATA_DIR_CREATION", "false").lower() in {"1", "true", "yes"}
if not _skip_data_directory_creation:
    DATA_DIR.mkdir(parents=True, exist_ok=True)

_secret_key = os.environ.get("ASCEND_SECRET_KEY", "").strip()
if not _secret_key:
    secret_path = DATA_DIR / "secret_key"
    try:
        _secret_key = secret_path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        if _skip_data_directory_creation:
            raise RuntimeError("ASCEND_SECRET_KEY must be set when data-directory creation is disabled.")
        _secret_key = get_random_secret_key()
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        secret_path.write_text(_secret_key, encoding="utf-8")
        try:
            secret_path.chmod(0o600)
        except OSError:
            pass

SECRET_KEY = _secret_key
DEBUG = os.environ.get("ASCEND_DEBUG", "false").lower() in {"1", "true", "yes"}


def _csv_environment_setting(name):
    return [item.strip() for item in os.environ.get(name, "").split(",") if item.strip()]


# Local development remains loopback-only by default. Render supplies its exact
# service hostname and HTTPS origin as runtime environment variables.
ALLOWED_HOSTS = _csv_environment_setting("ASCEND_ALLOWED_HOSTS")
_render_hostname = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").strip()
if _render_hostname and _render_hostname not in ALLOWED_HOSTS:
    ALLOWED_HOSTS.append(_render_hostname)
if not ALLOWED_HOSTS:
    ALLOWED_HOSTS = ["127.0.0.1", "localhost"]
if any("*" in host for host in ALLOWED_HOSTS):
    raise ImproperlyConfigured("ASCEND_ALLOWED_HOSTS must contain exact hostnames; wildcards are not allowed.")

CSRF_TRUSTED_ORIGINS = []
for _origin in _csv_environment_setting("ASCEND_CSRF_TRUSTED_ORIGINS"):
    _parsed_origin = urlsplit(_origin)
    if (
        _parsed_origin.scheme in {"https", "http"}
        and _parsed_origin.netloc
        and not _parsed_origin.path
        and not _parsed_origin.query
        and not _parsed_origin.fragment
        and not _parsed_origin.username
        and "*" not in _parsed_origin.netloc
    ):
        CSRF_TRUSTED_ORIGINS.append(f"{_parsed_origin.scheme}://{_parsed_origin.netloc}")
_render_url = os.environ.get("RENDER_EXTERNAL_URL", "").strip()
_parsed_render_url = urlsplit(_render_url)
if _parsed_render_url.scheme == "https" and _parsed_render_url.netloc:
    _render_origin = f"https://{_parsed_render_url.netloc}"
    if _render_origin not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append(_render_origin)

_trust_proxy = os.environ.get("ASCEND_TRUST_PROXY", "false").lower() in {"1", "true", "yes"}
_force_https = os.environ.get("ASCEND_FORCE_HTTPS", "false").lower() in {"1", "true", "yes"}
if _trust_proxy:
    # Render terminates TLS at its reverse proxy and forwards the original
    # scheme in this header. Never enable this behind an untrusted proxy.
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = _force_https
SESSION_COOKIE_SECURE = _force_https
CSRF_COOKIE_SECURE = _force_https
SECURE_HSTS_SECONDS = 31_536_000 if _force_https else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = _force_https

INSTALLED_APPS = [
    # Let WhiteNoise own /static/ even when Django DEBUG is false.
    "whitenoise.runserver_nostatic",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "workspace.apps.WorkspaceConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "workspace.middleware.ContentSecurityPolicyMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "workspace.middleware.UserTimezoneMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "ascend.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]
WSGI_APPLICATION = "ascend.wsgi.application"

_db_path = Path(os.environ.get("ASCEND_DB_PATH", DATA_DIR / "ascend.sqlite3")).resolve()
if not _skip_data_directory_creation:
    _db_path.parent.mkdir(parents=True, exist_ok=True)
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": _db_path,
        # SQLite has no row-level SELECT FOR UPDATE. IMMEDIATE acquires the
        # database's writer reservation when an atomic business transaction
        # begins, preventing read-then-write races across local processes.
        "OPTIONS": {"timeout": 20, "transaction_mode": "IMMEDIATE"},
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = Path(os.environ.get("ASCEND_STATIC_ROOT", BASE_DIR / "staticfiles")).resolve()
# The documented local runtime uses finders; Render collects compressed,
# content-hashed assets during its build. Neither mode needs a CDN.
_use_manifest_static = os.environ.get("ASCEND_USE_MANIFEST_STATIC", "false").lower() in {"1", "true", "yes"}
WHITENOISE_USE_FINDERS = not _use_manifest_static
WHITENOISE_AUTOREFRESH = True
WHITENOISE_ALLOW_ALL_ORIGINS = False
if _use_manifest_static:
    STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
    }
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "/accounts/login/"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/accounts/login/"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
