"""Django settings for the task-queue service.

Everything environment-specific comes from environment variables, so the same
code runs on a laptop (SQLite, zero setup) and in Docker (PostgreSQL).
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-insecure-change-me")
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"
ALLOWED_HOSTS = [
    h for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,host.docker.internal").split(",") if h
]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "drf_spectacular",
    "jobs",
]

MIDDLEWARE = [
    "jobs.middleware.MetricsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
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

# --- Database: PostgreSQL when POSTGRES_DB is set, otherwise SQLite -----------
if os.environ.get("POSTGRES_DB"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ["POSTGRES_DB"],
            "USER": os.environ.get("POSTGRES_USER", "taskqueue"),
            "PASSWORD": os.environ.get("POSTGRES_PASSWORD", "taskqueue"),
            "HOST": os.environ.get("POSTGRES_HOST", "localhost"),
            "PORT": os.environ.get("POSTGRES_PORT", "5432"),
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

AUTH_PASSWORD_VALIDATORS = []  # dev project; enable before exposing the admin publicly

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Django REST framework ----------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_AUTHENTICATION_CLASSES": ["jobs.auth.ApiKeyAuthentication"],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 50,
    # API is open for now; API-key auth + per-client rate limits come with the
    # "fairness" phase of the roadmap.
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.AllowAny"],
}

SPECTACULAR_SETTINGS = {
    "TITLE": "Task Queue API",
    "DESCRIPTION": "Submit background jobs and track them through their lifecycle.",
    "VERSION": "0.1.0",
    "SERVE_INCLUDE_SCHEMA": False,
}

# Expose /metrics for Prometheus. It is unauthenticated: keep it on a private network.
METRICS_ENABLED = os.environ.get("METRICS_ENABLED", "1") == "1"

# --- Job queue behaviour ------------------------------------------------------
# Dotted path to the class that pushes job ids onto the broker (Redis comes next).
JOB_PUBLISHER = os.environ.get("JOB_PUBLISHER", "jobs.queue.LoggingPublisher")
JOB_DEFAULT_MAX_ATTEMPTS = 3
JOB_BACKOFF_BASE_SECONDS = 2
JOB_BACKOFF_CAP_SECONDS = 300
JOB_VISIBILITY_TIMEOUT_SECONDS = 60

# --- Redis (broker) -----------------------------------------------------------
REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
JOB_STREAM = os.environ.get("JOB_STREAM", "taskqueue:jobs")
JOB_CONSUMER_GROUP = os.environ.get("JOB_CONSUMER_GROUP", "workers")
# A job that is still `queued` this long after being published is published again
# (covers Redis losing messages). Duplicates are harmless, see jobs/worker.py.
JOB_REPUBLISH_AFTER_SECONDS = int(os.environ.get("JOB_REPUBLISH_AFTER_SECONDS", "300"))

# --- API keys and rate limiting -----------------------------------------------
# When true, every /api/v1/jobs/ request needs a valid X-API-Key header.
JOB_API_KEY_REQUIRED = os.environ.get("JOB_API_KEY_REQUIRED", "0") == "1"
# "memory" (per process, no setup), "redis" (shared across processes), or "off".
RATE_LIMIT_BACKEND = os.environ.get("RATE_LIMIT_BACKEND", "memory")
# Limits for requests without an API key (keyed by IP address).
RATE_LIMIT_ANON_PER_MINUTE = int(os.environ.get("RATE_LIMIT_ANON_PER_MINUTE", "60"))
RATE_LIMIT_ANON_BURST = int(os.environ.get("RATE_LIMIT_ANON_BURST", "20"))

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {"jobs": {"handlers": ["console"], "level": "INFO"}},
}
