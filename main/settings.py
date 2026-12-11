import tempfile
from pathlib import Path
from urllib.parse import urlparse

import django_stubs_ext
import environ
from django.core.exceptions import ImproperlyConfigured

from main.cronjobs import BEAT_SCHEDULES, SENTRY_MONITOR_CONFIGS, CeleryQueue
from main.logging import log_render_extra_context
from main.sentry import init_sentry

BASE_DIR = Path(__file__).resolve().parent.parent

# Every environment variable the project reads is declared here with its type and,
# when optional, its default. Variables without a default are required.
env = environ.Env(
    # Django
    DJANGO_DEBUG=(bool, False),
    DJANGO_SECRET_KEY=str,
    DJANGO_TIME_ZONE=(str, "UTC"),
    DJANGO_ALLOWED_HOSTS=(list, []),
    DJANGO_CSRF_TRUSTED_ORIGINS=(list, []),
    DJANGO_APP_TYPE=(str, "web"),  # web, worker, beat; banjo-helm sets it per component
    # App
    APP_ENVIRONMENT=(str, "development"),  # development, alpha, staging, production
    APP_DOMAIN=str,  # Public URL of this backend, e.g. https://api.example.com
    APP_LOG_LEVEL=(str, "INFO"),
    APP_RELEASE=(str, ""),  # Image tag of this build; Sentry release
    # Database
    POSTGRES_DB=str,
    POSTGRES_USER=str,
    POSTGRES_PASSWORD=str,
    POSTGRES_HOST=str,
    POSTGRES_PORT=(int, 5432),
    POSTGRES_SSLMODE=(str, "prefer"),  # libpq sslmode: prefer, require, verify-full, ...
    # Cache (Redis protocol; Dragonfly in every target)
    CACHE_REDIS_URL=str,  # redis://dragonfly:6379/0
    # Celery broker and result backend (Redis protocol; Dragonfly in every target)
    CELERY_REDIS_URL=str,  # redis://dragonfly:6379/1
    CELERY_TASK_ALWAYS_EAGER=(bool, False),  # true runs tasks inline in the caller, without a worker
    # Sentry
    SENTRY_DSN=(str, ""),  # Empty: Sentry is not initialized
    SENTRY_TRACES_SAMPLE_RATE=(float, 0.0),  # 0.0 to 1.0; /healthz/* requests are never sampled
    SENTRY_MONITOR_CELERY_BEAT_TASKS=(bool, True),  # Sentry Crons check-ins for the beat jobs in main/cronjobs.py
    # Storage (S3). false: local filesystem under .data/
    AWS_S3_ENABLED=(bool, False),
    AWS_S3_ENDPOINT_URL=(str, ""),  # Empty: AWS S3 for AWS_S3_REGION_NAME
    AWS_S3_PUBLIC_ENDPOINT_URL=(str, ""),  # Endpoint in file URLs, when browsers reach S3 elsewhere
    AWS_S3_REGION_NAME=(str, "us-east-1"),
    AWS_S3_ACCESS_KEY_ID=(str, ""),  # Empty: boto3 default credential chain
    AWS_S3_SECRET_ACCESS_KEY=(str, ""),
    AWS_S3_MEDIA_BUCKET_NAME=(str, ""),  # Private; required when AWS_S3_ENABLED
    AWS_S3_STATIC_BUCKET_NAME=(str, ""),  # Public read; required when AWS_S3_ENABLED
    AWS_S3_STATIC_CUSTOM_DOMAIN=(str, ""),  # e.g. a CloudFront host; empty: URLs on the S3 endpoint
    # Runs
    HAWK_PUBLIC_URL=(str, ""),  # Base of the run page URLs sent to Helix; empty: APP_DOMAIN
    HAWK_BACKGROUND_QUEUE_LIMIT=(int, 5000),  # Most queued background entities; a push beyond it gets 429
    HAWK_CACHE_TTL_DAYS=(int, 30),  # Days a job result stays in the result cache
    HAWK_MAX_CLAIM_ATTEMPTS=(int, 3),  # Claims of one entity before it fails; each lost claim is a dead worker
    # Write-back to Helix
    HAWK_HELIX_WRITER=(str, "fake"),  # fake (records writes in memory, never calls Helix) or pyhelix
    HELIX_BASE_DOMAIN=(str, ""),  # Helix API base URL, e.g. https://helix-tools-api.idmcdb.org; required for pyhelix
    HELIX_EMAIL=(str, ""),  # Helix service account; required for pyhelix
    HELIX_PASSWORD=(str, ""),  # Secret; required for pyhelix
    HAWK_WRITEBACK_INTERVAL_MINUTES=(int, 5),  # Minutes between background flushes
    HAWK_WRITEBACK_MAX_ENTITIES=(
        int,
        2000,
    ),  # Most entities in one Helix bulk edit; 1 to 5000 (HULK_BULK_EDIT_MAX_LINES)
    HAWK_WRITEBACK_MAX_BYTES=(int, 8_000_000),  # Largest bulk-edit file; 1 to 10485760 (HULK_BULK_EDIT_MAX_BYTES)
    HAWK_WRITEBACK_MAX_ATTEMPTS=(
        int,
        5,
    ),  # Write errors before a priority entity fails; tries of one priority write task
    HAWK_READY_MAX_AGE_HOURS=(int, 24),  # Hours an entity may wait for its write-back before it fails
    # Jobs (mocked data-team jobs, apps/jobs/mocks/)
    HAWK_MOCK_DELAY_SECONDS=(float, 0.0),  # sleep per entity
    HAWK_MOCK_FAILURE_RATE=(float, 0.0),  # 0.0 to 1.0; share of entities that fail, chosen by entity id
)

DEBUG = env.bool("DJANGO_DEBUG")
SECRET_KEY = env.str("DJANGO_SECRET_KEY")
APP_ENVIRONMENT = env.str("APP_ENVIRONMENT")
APP_TYPE = env.str("DJANGO_APP_TYPE")

APP_DOMAIN = urlparse(env.str("APP_DOMAIN"))
APP_ORIGIN = f"{APP_DOMAIN.scheme}://{APP_DOMAIN.netloc}"

ALLOWED_HOSTS = [APP_DOMAIN.hostname, *env.list("DJANGO_ALLOWED_HOSTS")]
CSRF_TRUSTED_ORIGINS = [APP_ORIGIN, *env.list("DJANGO_CSRF_TRUSTED_ORIGINS")]

# TLS terminates at the ingress, which sets X-Forwarded-Proto.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = APP_DOMAIN.scheme == "https"
CSRF_COOKIE_SECURE = APP_DOMAIN.scheme == "https"

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.gis",
    # External
    "strawberry_django",
    "ninja",
    "banjo_utils",
    # Internal
    "apps.common",
    "apps.users",
    "apps.api_clients",
    "apps.jobs",
    "apps.runs",
]

MIDDLEWARE = [
    # Serves /healthz/live/ and /healthz/ready/ before ALLOWED_HOSTS and any other middleware.
    "banjo_utils.health.HealthProbeMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "main.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "main.wsgi.application"
ASGI_APPLICATION = "main.asgi.application"

# Database
DATABASES = {
    "default": {
        "ENGINE": "django.contrib.gis.db.backends.postgis",
        "NAME": env.str("POSTGRES_DB"),
        "USER": env.str("POSTGRES_USER"),
        "PASSWORD": env.str("POSTGRES_PASSWORD"),
        "HOST": env.str("POSTGRES_HOST"),
        "PORT": env.int("POSTGRES_PORT"),
        "OPTIONS": {"sslmode": env.str("POSTGRES_SSLMODE")},
    },
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Cache
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": env.str("CACHE_REDIS_URL"),
        "KEY_PREFIX": "dj-cache",
    },
}

# Celery: read by main/celery.py through the CELERY_ namespace
CELERY_BROKER_URL = env.str("CELERY_REDIS_URL")
CELERY_RESULT_BACKEND = CELERY_BROKER_URL
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_TIMEZONE = env.str("DJANGO_TIME_ZONE")
CELERY_TASK_DEFAULT_QUEUE = CeleryQueue.default.name
CELERY_TASK_ROUTES = {"apps.runs.tasks.drain_queue": {"queue": CeleryQueue.jobs.name}}
CELERY_TASK_ALWAYS_EAGER = env.bool("CELERY_TASK_ALWAYS_EAGER")
CELERY_TASK_EAGER_PROPAGATES = True
CELERY_TASK_SOFT_TIME_LIMIT = 30 * 60
CELERY_TASK_TIME_LIMIT = 35 * 60
# Touches $BANJO_CELERY_HEARTBEAT_FILE (default /tmp/celery_beat_heartbeat) after each tick; banjo-celery-probe reads it.
CELERY_BEAT_SCHEDULER = "banjo_utils.celery_health.persistent.HeartbeatPersistentScheduler"
CELERY_BEAT_SCHEDULE_FILENAME = str(Path(tempfile.gettempdir()) / "celerybeat-schedule")
# Jobs are defined in SCHEDULES in main/cronjobs.py.
CELERY_BEAT_SCHEDULE = BEAT_SCHEDULES

# Auth
AUTH_USER_MODEL = "users.User"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Internationalization
LANGUAGE_CODE = "en-us"
TIME_ZONE = env.str("DJANGO_TIME_ZONE")
USE_I18N = True
USE_TZ = True

# Storage: STORAGES["default"] holds uploads (media), STORAGES["staticfiles"] holds
# collectstatic output. Both are S3 buckets when AWS_S3_ENABLED, else local directories.
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / ".data/static"
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / ".data/media"
AWS_S3_ENABLED = env.bool("AWS_S3_ENABLED")
if AWS_S3_ENABLED:
    for name in ("AWS_S3_MEDIA_BUCKET_NAME", "AWS_S3_STATIC_BUCKET_NAME"):
        if not env.str(name):
            raise ImproperlyConfigured(f"{name} is required when AWS_S3_ENABLED is true")
    s3_options = {
        "endpoint_url": env.str("AWS_S3_ENDPOINT_URL") or None,
        "public_endpoint_url": env.str("AWS_S3_PUBLIC_ENDPOINT_URL") or None,
        "region_name": env.str("AWS_S3_REGION_NAME"),
        "access_key": env.str("AWS_S3_ACCESS_KEY_ID") or None,
        "secret_key": env.str("AWS_S3_SECRET_ACCESS_KEY") or None,
        "signature_version": "s3v4",
        "default_acl": None,  # objects inherit the bucket's access; the static bucket policy allows public reads
    }
    storage_backends = {
        "default": {
            "BACKEND": "main.storages.S3Storage",
            "OPTIONS": {
                **s3_options,
                "bucket_name": env.str("AWS_S3_MEDIA_BUCKET_NAME"),
                "querystring_auth": True,  # presigned URLs
                "querystring_expire": 60 * 60,  # seconds a presigned URL stays valid
                "file_overwrite": False,  # a second upload with the same name gets a suffix
            },
        },
        "staticfiles": {
            "BACKEND": "main.storages.S3Storage",
            "OPTIONS": {
                **s3_options,
                "bucket_name": env.str("AWS_S3_STATIC_BUCKET_NAME"),
                "querystring_auth": False,  # plain URLs
                "custom_domain": env.str("AWS_S3_STATIC_CUSTOM_DOMAIN") or None,
                "file_overwrite": True,  # collectstatic replaces files in place
            },
        },
    }
else:
    storage_backends = {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
STORAGES = storage_backends

# Logging: one console handler. The render_extra_context filter adds the thread
# name and the `extra=log_extra(...)` context to each line (main/logging.py).
APP_LOG_LEVEL = env.str("APP_LOG_LEVEL")
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "render_extra_context": {
            "()": "django.utils.log.CallbackFilter",
            "callback": log_render_extra_context,
        },
    },
    "formatters": {
        "simple": {
            "format": "%(asctime)s %(_thread_name)s/%(levelname)s %(name)s: %(message)s%(_context)s",
            "datefmt": "%Y-%m-%dT%H:%M:%S%z",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "simple",
            "filters": ["render_extra_context"],
        },
    },
    "loggers": {
        name: {"level": APP_LOG_LEVEL, "handlers": ["console"], "propagate": False}
        for name in ("apps", "main", "celery", "django")
    },
    "root": {
        "handlers": ["console"],
        "level": APP_LOG_LEVEL,
    },
}

# Runs
HAWK_PUBLIC_URL = (env.str("HAWK_PUBLIC_URL") or env.str("APP_DOMAIN")).rstrip("/")
HAWK_BACKGROUND_QUEUE_LIMIT = env.int("HAWK_BACKGROUND_QUEUE_LIMIT")
HAWK_CACHE_TTL_DAYS = env.int("HAWK_CACHE_TTL_DAYS")
HAWK_MAX_CLAIM_ATTEMPTS = env.int("HAWK_MAX_CLAIM_ATTEMPTS")

# Write-back to Helix
HAWK_HELIX_WRITER = env.str("HAWK_HELIX_WRITER")
HELIX_BASE_DOMAIN = env.str("HELIX_BASE_DOMAIN")
HELIX_EMAIL = env.str("HELIX_EMAIL")
HELIX_PASSWORD = env.str("HELIX_PASSWORD")
if HAWK_HELIX_WRITER not in ("fake", "pyhelix"):
    raise ImproperlyConfigured("HAWK_HELIX_WRITER must be fake or pyhelix")
if HAWK_HELIX_WRITER == "pyhelix":
    for name in ("HELIX_BASE_DOMAIN", "HELIX_EMAIL", "HELIX_PASSWORD"):
        if not env.str(name):
            raise ImproperlyConfigured(f"{name} is required when HAWK_HELIX_WRITER is pyhelix")
HAWK_WRITEBACK_INTERVAL_MINUTES = env.int("HAWK_WRITEBACK_INTERVAL_MINUTES")
HAWK_WRITEBACK_MAX_ENTITIES = env.int("HAWK_WRITEBACK_MAX_ENTITIES")
# Helix fails a bulk edit of more than HULK_BULK_EDIT_MAX_LINES (5000) lines as a whole, after accepting it.
if not 1 <= HAWK_WRITEBACK_MAX_ENTITIES <= 5000:
    raise ImproperlyConfigured("HAWK_WRITEBACK_MAX_ENTITIES must be between 1 and 5000 (Helix's HULK_BULK_EDIT_MAX_LINES)")
HAWK_WRITEBACK_MAX_BYTES = env.int("HAWK_WRITEBACK_MAX_BYTES")
# Helix refuses a bulk-edit file over HULK_BULK_EDIT_MAX_BYTES (10485760 by default).
if not 1 <= HAWK_WRITEBACK_MAX_BYTES <= 10_485_760:
    raise ImproperlyConfigured(
        "HAWK_WRITEBACK_MAX_BYTES must be between 1 and 10485760 (Helix's default HULK_BULK_EDIT_MAX_BYTES)",
    )
HAWK_WRITEBACK_MAX_ATTEMPTS = env.int("HAWK_WRITEBACK_MAX_ATTEMPTS")
HAWK_READY_MAX_AGE_HOURS = env.int("HAWK_READY_MAX_AGE_HOURS")

# Jobs
HAWK_MOCK_DELAY_SECONDS = env.float("HAWK_MOCK_DELAY_SECONDS")
HAWK_MOCK_FAILURE_RATE = env.float("HAWK_MOCK_FAILURE_RATE")
if not 0 <= HAWK_MOCK_FAILURE_RATE <= 1:
    raise ImproperlyConfigured("HAWK_MOCK_FAILURE_RATE must be between 0 and 1")

# Sentry: one init for web, worker and beat, which all load this module.
SENTRY_ENABLED = init_sentry(
    dsn=env.str("SENTRY_DSN"),
    environment=APP_ENVIRONMENT,
    release=env.str("APP_RELEASE"),
    app_type=APP_TYPE,
    traces_sample_rate=env.float("SENTRY_TRACES_SAMPLE_RATE"),
    monitor_beat_tasks=env.bool("SENTRY_MONITOR_CELERY_BEAT_TASKS"),
    cron_monitor_configs=SENTRY_MONITOR_CONFIGS,
)

# Django classes that django-stubs types as generic (`admin.ModelAdmin[ApiClient]` and others)
# accept type arguments at runtime.
django_stubs_ext.monkeypatch()
