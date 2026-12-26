"""Tests for production security validators, auth API throttling, and Celery Beat reservation cleanup."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
import secrets

import pytest
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.utils import timezone

from apps.inventory.models import Inventory, ReservationStatus, StockReservation
from apps.inventory.tasks import release_expired_reservations_task
from apps.orders.models import Order, OrderStatus
from config.celery import app as celery_app
from config.security import build_database_config, validate_production_security


def _valid_prod_kwargs() -> dict:
    return {
        "is_production": True,
        "secret_key": secrets.token_urlsafe(48),
        "webhook_secret": secrets.token_urlsafe(32),
        "allowed_hosts": ["commercehub.example.com"],
        "csrf_trusted_origins": ["https://commercehub.example.com"],
        "cors_allow_all_origins": False,
        "secure_ssl_redirect": True,
        "session_cookie_secure": True,
        "csrf_cookie_secure": True,
        "secure_hsts_seconds": 31536000,
        "email_backend": "django.core.mail.backends.smtp.EmailBackend",
        "email_host": "smtp.sendgrid.net",
        "default_from_email": "noreply@commercehub.example.com",
    }


class TestProductionSecurityValidation:
    def test_valid_production_security_configuration_passes(self):
        validate_production_security(**_valid_prod_kwargs())

    @pytest.mark.parametrize(
        "bad_secret",
        [
            "",
            "short-secret-key",
            "change-me-" + "a" * 60,
            "insecure-" + secrets.token_urlsafe(48),
            "a" * 64,  # low entropy
        ],
    )
    def test_weak_secret_key_rejected_in_production(self, bad_secret):
        kwargs = _valid_prod_kwargs()
        kwargs["secret_key"] = bad_secret
        with pytest.raises(ImproperlyConfigured, match="DJANGO_SECRET_KEY"):
            validate_production_security(**kwargs)

    @pytest.mark.parametrize(
        "bad_webhook",
        [
            "",
            "too-short",
            "dev-commercehub-" + secrets.token_urlsafe(32),
            "x" * 40,  # low entropy
        ],
    )
    def test_weak_webhook_secret_rejected_in_production(self, bad_webhook):
        kwargs = _valid_prod_kwargs()
        kwargs["webhook_secret"] = bad_webhook
        with pytest.raises(ImproperlyConfigured, match="PAYMENT_WEBHOOK_SECRET"):
            validate_production_security(**kwargs)

    @pytest.mark.parametrize(
        "bad_hosts",
        [
            [],
            ["*"],
            ["https://commercehub.example.com"],
            ["commercehub.example.com/api"],
        ],
    )
    def test_invalid_allowed_hosts_rejected_in_production(self, bad_hosts):
        kwargs = _valid_prod_kwargs()
        kwargs["allowed_hosts"] = bad_hosts
        with pytest.raises(ImproperlyConfigured, match="ALLOWED_HOSTS"):
            validate_production_security(**kwargs)

    @pytest.mark.parametrize(
        "bad_origins",
        [
            [],
            ["http://commercehub.example.com"],
            ["commercehub.example.com"],
        ],
    )
    def test_invalid_csrf_trusted_origins_rejected_in_production(self, bad_origins):
        kwargs = _valid_prod_kwargs()
        kwargs["csrf_trusted_origins"] = bad_origins
        with pytest.raises(ImproperlyConfigured, match="CSRF_TRUSTED_ORIGINS"):
            validate_production_security(**kwargs)

    def test_insecure_cookies_hsts_cors_and_email_rejected_in_production(self):
        # Insecure session cookie
        kw = _valid_prod_kwargs()
        kw["session_cookie_secure"] = False
        with pytest.raises(ImproperlyConfigured, match="SESSION_COOKIE_SECURE"):
            validate_production_security(**kw)

        # Insecure CSRF cookie
        kw = _valid_prod_kwargs()
        kw["csrf_cookie_secure"] = False
        with pytest.raises(ImproperlyConfigured, match="CSRF_COOKIE_SECURE"):
            validate_production_security(**kw)

        # Insufficient HSTS
        kw = _valid_prod_kwargs()
        kw["secure_hsts_seconds"] = 3600
        with pytest.raises(ImproperlyConfigured, match="SECURE_HSTS_SECONDS"):
            validate_production_security(**kw)

        # Wildcard CORS
        kw = _valid_prod_kwargs()
        kw["cors_allow_all_origins"] = True
        with pytest.raises(ImproperlyConfigured, match="CORS_ALLOW_ALL_ORIGINS"):
            validate_production_security(**kw)

        # Console email backend
        kw = _valid_prod_kwargs()
        kw["email_backend"] = "django.core.mail.backends.console.EmailBackend"
        with pytest.raises(ImproperlyConfigured, match="EMAIL_BACKEND"):
            validate_production_security(**kw)

        # Missing SMTP host
        kw = _valid_prod_kwargs()
        kw["email_host"] = ""
        with pytest.raises(ImproperlyConfigured, match="EMAIL_HOST"):
            validate_production_security(**kw)

        # .local sender address
        kw = _valid_prod_kwargs()
        kw["default_from_email"] = "noreply@commercehub.local"
        with pytest.raises(ImproperlyConfigured, match="DEFAULT_FROM_EMAIL"):
            validate_production_security(**kw)


class TestDatabaseConfigFallback:
    def _base_db_kwargs(self, **overrides) -> dict:
        defaults = {
            "base_dir": Path("/tmp"),
            "is_production": False,
            "database_url": None,
            "postgres_db": None,
            "postgres_user": None,
            "postgres_password": None,
            "postgres_host": None,
            "postgres_port": None,
            "use_sqlite": False,
        }
        defaults.update(overrides)
        return defaults

    def test_missing_database_config_fails_fast_instead_of_silent_sqlite_fallback(self):
        with pytest.raises(ImproperlyConfigured, match="Database configuration is missing"):
            build_database_config(**self._base_db_kwargs(is_production=False))

        with pytest.raises(ImproperlyConfigured, match="Database configuration is missing"):
            build_database_config(**self._base_db_kwargs(is_production=True))

    def test_sqlite_forbidden_in_production_even_when_requested(self):
        with pytest.raises(ImproperlyConfigured, match="USE_SQLITE=True is not permitted in production"):
            build_database_config(**self._base_db_kwargs(is_production=True, use_sqlite=True))

        with pytest.raises(ImproperlyConfigured, match="must use PostgreSQL"):
            build_database_config(
                **self._base_db_kwargs(
                    is_production=True,
                    database_url="sqlite:///tmp/test.sqlite3",
                )
            )

    def test_production_postgresql_database_url_succeeds(self):
        cfg = build_database_config(
            **self._base_db_kwargs(
                is_production=True,
                database_url="postgres://commercehub:strongpass@db:5432/commercehub",
            )
        )
        assert cfg["ENGINE"] == "django.db.backends.postgresql"
        assert cfg["NAME"] == "commercehub"
        assert cfg["HOST"] == "db"

    def test_production_postgres_env_requires_password(self):
        with pytest.raises(ImproperlyConfigured, match="POSTGRES_PASSWORD"):
            build_database_config(
                **self._base_db_kwargs(
                    is_production=True,
                    postgres_db="commercehub",
                    postgres_user="commercehub",
                    postgres_password="",
                )
            )

    def test_explicit_sqlite_opt_in_allowed_outside_production(self):
        cfg = build_database_config(**self._base_db_kwargs(is_production=False, use_sqlite=True))
        assert cfg["ENGINE"] == "django.db.backends.sqlite3"


@pytest.mark.django_db
class TestAuthRateLimitingAndCeleryScheduling:
    def test_login_and_password_reset_rate_limiting_enforced(self, api_client, customer_user, monkeypatch):
        from apps.common.throttling import LoginRateThrottle, PasswordResetRateThrottle

        monkeypatch.setattr(LoginRateThrottle, "get_rate", lambda self: "2/min")
        monkeypatch.setattr(PasswordResetRateThrottle, "get_rate", lambda self: "2/hour")
        cache.clear()

        # Login: 2 attempts allowed, 3rd throttled with 429
        for _ in range(2):
            resp = api_client.post(
                "/api/auth/login/",
                {"email": customer_user.email, "password": "WrongPassword123!"},
                format="json",
            )
            assert resp.status_code == 400

        throttled_login = api_client.post(
            "/api/auth/login/",
            {"email": customer_user.email, "password": "WrongPassword123!"},
            format="json",
        )
        assert throttled_login.status_code == 429

        # Password reset: 2 attempts allowed, 3rd throttled with 429
        for _ in range(2):
            resp = api_client.post(
                "/api/auth/password-reset/",
                {"email": customer_user.email},
                format="json",
            )
            assert resp.status_code == 200

        throttled_reset = api_client.post(
            "/api/auth/password-reset/",
            {"email": customer_user.email},
            format="json",
        )
        assert throttled_reset.status_code == 429

    def test_celery_beat_schedule_and_periodic_reservation_cleanup_task(
        self, auth_client, customer_user, make_product, make_address
    ):
        # Verify Celery Beat schedule contains the periodic cleanup task
        schedule = settings.CELERY_BEAT_SCHEDULE
        assert "release-expired-inventory-reservations" in schedule
        entry = schedule["release-expired-inventory-reservations"]
        assert entry["task"] == "apps.inventory.tasks.release_expired_reservations_task"
        assert celery_app.conf.beat_schedule == schedule

        # Create a checkout with reserved stock and expire it
        product = make_product(price=Decimal("35.00"), stock=4)
        addr = make_address(customer_user)
        cust = auth_client(customer_user)

        cust.post("/api/cart/items/", {"product_id": product.id, "quantity": 2}, format="json")
        order_id = cust.post("/api/checkout/", {"shipping_address_id": addr.id}, format="json").data["id"]

        expired_at = timezone.now() - timedelta(minutes=10)
        Order.objects.filter(id=order_id).update(reservation_expires_at=expired_at)
        StockReservation.objects.filter(order_id=order_id).update(expires_at=expired_at)

        # Execute the Celery task (runs eagerly in test mode)
        async_result = release_expired_reservations_task.delay()
        assert async_result.get() == {"released_reservations": 1}

        inv = Inventory.objects.get(product=product)
        assert inv.on_hand == 4
        assert inv.reserved == 0
        assert inv.available == 4
        assert Order.objects.get(id=order_id).status == OrderStatus.CANCELLED
        assert StockReservation.objects.get(order_id=order_id).status == ReservationStatus.EXPIRED
