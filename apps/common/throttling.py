"""DRF rate-limiting throttle classes protecting sensitive authentication endpoints."""

from __future__ import annotations

from rest_framework.request import Request
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.views import APIView


class _IPOrUserRateThrottle(SimpleRateThrottle):
    """
    Rate-limits requests per authenticated user ID or client IP address.
    Uses `self.scope` directly against `REST_FRAMEWORK['DEFAULT_THROTTLE_RATES']`.
    """

    def get_cache_key(self, request: Request, view: APIView) -> str:
        if request.user and request.user.is_authenticated:
            ident = f"user-{request.user.pk}"
        else:
            ident = self.get_ident(request)
        return self.cache_format % {"scope": self.scope, "ident": ident}


class LoginRateThrottle(_IPOrUserRateThrottle):
    """Strict rate limit on login attempts to mitigate credential stuffing and brute force."""

    scope = "auth_login"


class PasswordResetRateThrottle(_IPOrUserRateThrottle):
    """Strict rate limit on password reset requests and confirmations."""

    scope = "auth_password_reset"


class RegisterRateThrottle(_IPOrUserRateThrottle):
    """Rate limit on public account registration."""

    scope = "auth_register"


class WebhookRateThrottle(_IPOrUserRateThrottle):
    """Generous throttle scope for incoming payment webhooks."""

    scope = "webhook"
