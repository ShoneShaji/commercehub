"""
Production security configuration validators.

Enforces fail-fast startup checks when running in production (`IS_PRODUCTION=True`):
- Strong cryptographic SECRET_KEY and PAYMENT_WEBHOOK_SECRET (no defaults/placeholders)
- Validated ALLOWED_HOSTS (no wildcards or URLs) and HTTPS-only CSRF_TRUSTED_ORIGINS
- Secure session/CSRF cookies and HSTS behind HTTPS
- Real production email delivery backend (SMTP/third-party, never console/dummy)
- Disallows wildcard CORS in production
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlparse

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

WEAK_SECRET_MARKERS = (
    "change-me",
    "insecure",
    "placeholder",
    "dev-commercehub",
    "django-insecure",
    "secret-key",
    "replace-me",
)

NON_PRODUCTION_EMAIL_BACKENDS = {
    "django.core.mail.backends.console.EmailBackend",
    "django.core.mail.backends.dummy.EmailBackend",
    "django.core.mail.backends.locmem.EmailBackend",
    "django.core.mail.backends.filebased.EmailBackend",
}


def _is_weak_secret(value: str, *, min_length: int) -> bool:
    cleaned = (value or "").strip()
    if len(cleaned) < min_length:
        return True
    lowered = cleaned.lower()
    if any(marker in lowered for marker in WEAK_SECRET_MARKERS):
        return True
    if len(set(cleaned)) < 8:
        return True
    return False


def validate_allowed_hosts(hosts: Sequence[str], *, is_production: bool) -> None:
    if is_production and not hosts:
        raise ImproperlyConfigured("DJANGO_ALLOWED_HOSTS must be set in production.")
    for host in hosts:
        if is_production and host == "*":
            raise ImproperlyConfigured("Wildcard '*' is not permitted in ALLOWED_HOSTS in production.")
        if "://" in host or "/" in host or " " in host:
            raise ImproperlyConfigured(
                f"Invalid ALLOWED_HOSTS entry '{host}': supply bare hostnames without scheme or path."
            )


def validate_csrf_trusted_origins(origins: Sequence[str], *, is_production: bool) -> None:
    if is_production and not origins:
        raise ImproperlyConfigured("CSRF_TRUSTED_ORIGINS must include your HTTPS origin(s) in production.")
    for origin in origins:
        parsed = urlparse(origin)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ImproperlyConfigured(
                f"Invalid CSRF_TRUSTED_ORIGINS entry '{origin}': must include scheme and host (e.g. https://example.com)."
            )
        if is_production and parsed.scheme != "https":
            raise ImproperlyConfigured(
                f"Insecure CSRF_TRUSTED_ORIGINS entry '{origin}': production origins must use https://."
            )


def validate_production_security(
    *,
    is_production: bool,
    secret_key: str,
    webhook_secret: str,
    allowed_hosts: Sequence[str],
    csrf_trusted_origins: Sequence[str],
    cors_allow_all_origins: bool,
    secure_ssl_redirect: bool,
    session_cookie_secure: bool,
    csrf_cookie_secure: bool,
    secure_hsts_seconds: int,
    email_backend: str,
    email_host: str,
    default_from_email: str,
) -> None:
    """Validate all security-critical settings; fails fast in production."""
    validate_allowed_hosts(allowed_hosts, is_production=is_production)
    validate_csrf_trusted_origins(csrf_trusted_origins, is_production=is_production)

    if not is_production:
        return

    if _is_weak_secret(secret_key, min_length=50):
        raise ImproperlyConfigured(
            "DJANGO_SECRET_KEY must be a strong random secret (>= 50 chars, high entropy, no placeholders) in production."
        )

    if _is_weak_secret(webhook_secret, min_length=32):
        raise ImproperlyConfigured(
            "PAYMENT_WEBHOOK_SECRET must be a strong random secret (>= 32 chars, no placeholders) in production."
        )

    if cors_allow_all_origins:
        raise ImproperlyConfigured("CORS_ALLOW_ALL_ORIGINS must be False in production.")

    if secure_ssl_redirect and (not session_cookie_secure or not csrf_cookie_secure):
        raise ImproperlyConfigured(
            "SESSION_COOKIE_SECURE and CSRF_COOKIE_SECURE must be True when SECURE_SSL_REDIRECT is enabled."
        )

    if not session_cookie_secure or not csrf_cookie_secure:
        raise ImproperlyConfigured(
            "SESSION_COOKIE_SECURE and CSRF_COOKIE_SECURE must be True in production."
        )

    if secure_hsts_seconds < 31536000:
        raise ImproperlyConfigured(
            "SECURE_HSTS_SECONDS must be at least 31536000 (1 year) in production."
        )

    if email_backend in NON_PRODUCTION_EMAIL_BACKENDS:
        raise ImproperlyConfigured(
            f"EMAIL_BACKEND '{email_backend}' is not suitable for production password-reset delivery. "
            "Configure SMTP or a transactional email provider."
        )

    if email_backend == "django.core.mail.backends.smtp.EmailBackend":
        if not email_host or email_host.strip().lower() in {"localhost", "127.0.0.1"}:
            raise ImproperlyConfigured(
                "EMAIL_HOST must be configured to a real SMTP host in production."
            )

    if not default_from_email or default_from_email.endswith(".local"):
        raise ImproperlyConfigured(
            "DEFAULT_FROM_EMAIL must be a valid production sender address (not *.local)."
        )


def build_database_config(
    *,
    base_dir: Path,
    is_production: bool,
    database_url: str | None,
    postgres_db: str | None,
    postgres_user: str | None,
    postgres_password: str | None,
    postgres_host: str | None,
    postgres_port: str | None,
    use_sqlite: bool,
    conn_max_age: int = 600,
) -> dict[str, Any]:
    """
    Resolve Django DATABASES['default'] without silent SQLite fallback.

    Rules:
    - Production (`is_production=True`) strictly requires PostgreSQL and rejects
      `USE_SQLITE=True` or non-PostgreSQL `DATABASE_URL` schemes.
    - Non-production environments use SQLite ONLY when `USE_SQLITE=True` is explicitly set.
    - If neither `DATABASE_URL` nor `POSTGRES_DB` is set (and `USE_SQLITE` is False),
      startup fails fast with `ImproperlyConfigured`.
    """
    if use_sqlite:
        if is_production:
            raise ImproperlyConfigured(
                "USE_SQLITE=True is not permitted in production. Configure PostgreSQL via DATABASE_URL."
            )
        return {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": base_dir / "db.sqlite3",
            "OPTIONS": {
                "timeout": 30,
                "transaction_mode": "IMMEDIATE",
            },
            "TEST": {
                "NAME": base_dir / ".test_db.sqlite3",
            },
        }

    cleaned_url = (database_url or "").strip()
    if cleaned_url:
        cfg = dj_database_url.parse(
            cleaned_url,
            conn_max_age=conn_max_age,
            conn_health_checks=True,
        )
        if is_production and cfg.get("ENGINE") != "django.db.backends.postgresql":
            raise ImproperlyConfigured(
                f"Production DATABASE_URL must use PostgreSQL (got '{cfg.get('ENGINE')}')."
            )
        return cfg

    cleaned_pg_db = (postgres_db or "").strip()
    if cleaned_pg_db:
        cleaned_password = (postgres_password or "").strip()
        cleaned_host = (postgres_host or "localhost").strip()
        if is_production and not cleaned_password:
            raise ImproperlyConfigured("POSTGRES_PASSWORD must be set in production.")
        return {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": cleaned_pg_db,
            "USER": (postgres_user or "commercehub").strip(),
            "PASSWORD": cleaned_password,
            "HOST": cleaned_host,
            "PORT": (postgres_port or "5432").strip(),
            "CONN_MAX_AGE": conn_max_age,
            "CONN_HEALTH_CHECKS": True,
        }

    raise ImproperlyConfigured(
        "Database configuration is missing. Set DATABASE_URL (or POSTGRES_DB) for PostgreSQL, "
        "or explicitly set USE_SQLITE=True for local development/testing."
    )
