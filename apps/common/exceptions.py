"""
Domain exception hierarchy and centralized DRF exception handler.

Guarantees:
- Consistent machine-readable error envelope: {"error": {"code", "message", "details", "request_id"}}
- Never leaks internal Python tracebacks, database errors, or secrets in API responses.
"""

from __future__ import annotations

import logging
from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError
from django.http import Http404
from rest_framework import status
from rest_framework.exceptions import APIException, ValidationError as DRFValidationError
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

logger = logging.getLogger(__name__)


class CommerceHubError(Exception):
    """Base domain exception with explicit HTTP status and stable error code."""

    status_code: int = status.HTTP_400_BAD_REQUEST
    default_code: str = "commercehub_error"
    default_message: str = "A business rule prevented this operation."

    def __init__(
        self,
        message: str | None = None,
        *,
        code: str | None = None,
        status_code: int | None = None,
        details: dict[str, Any] | list[Any] | None = None,
    ) -> None:
        self.message = message or self.default_message
        self.code = code or self.default_code
        if status_code is not None:
            self.status_code = status_code
        self.details = details or {}
        super().__init__(self.message)


class InsufficientStockError(CommerceHubError):
    status_code = status.HTTP_409_CONFLICT
    default_code = "insufficient_stock"
    default_message = "Requested quantity exceeds available inventory."


class ProductUnavailableError(CommerceHubError):
    status_code = status.HTTP_409_CONFLICT
    default_code = "product_unavailable"
    default_message = "One or more products are no longer available for purchase."


class EmptyCartError(CommerceHubError):
    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "empty_cart"
    default_message = "Your shopping cart is empty."


class CouponValidationError(CommerceHubError):
    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "invalid_coupon"
    default_message = "The coupon code is invalid or cannot be applied."


class InvalidStateTransitionError(CommerceHubError):
    status_code = status.HTTP_409_CONFLICT
    default_code = "invalid_state_transition"
    default_message = "The requested state transition is not permitted."


class IdempotencyConflictError(CommerceHubError):
    status_code = status.HTTP_409_CONFLICT
    default_code = "idempotency_conflict"
    default_message = "Idempotency key was already used with a different request payload."


class InvalidWebhookSignatureError(CommerceHubError):
    status_code = status.HTTP_401_UNAUTHORIZED
    default_code = "invalid_webhook_signature"
    default_message = "Webhook signature verification failed."


class PaymentProcessingError(CommerceHubError):
    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "payment_error"
    default_message = "Payment could not be processed."


def _extract_request_id(context: dict[str, Any]) -> str | None:
    request = context.get("request")
    if request is None:
        return None
    return getattr(request, "request_id", None)


def _format_error_payload(
    *,
    code: str,
    message: str,
    details: Any = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "error": {
            "code": code,
            "message": message,
            "details": details if details is not None else {},
        }
    }
    if request_id:
        payload["error"]["request_id"] = request_id
    return payload


def custom_exception_handler(exc: Exception, context: dict[str, Any]) -> Response:
    """Translate domain, Django, and DRF exceptions into a safe, uniform JSON envelope."""
    request_id = _extract_request_id(context)

    if isinstance(exc, CommerceHubError):
        return Response(
            _format_error_payload(
                code=exc.code,
                message=exc.message,
                details=exc.details,
                request_id=request_id,
            ),
            status=exc.status_code,
        )

    if isinstance(exc, DjangoValidationError):
        details = exc.message_dict if hasattr(exc, "message_dict") else {"non_field_errors": exc.messages}
        return Response(
            _format_error_payload(
                code="validation_error",
                message="Validation failed.",
                details=details,
                request_id=request_id,
            ),
            status=status.HTTP_400_BAD_REQUEST,
        )

    if isinstance(exc, IntegrityError):
        logger.warning("Database integrity error [request_id=%s]: %s", request_id, exc)
        return Response(
            _format_error_payload(
                code="integrity_conflict",
                message="The operation conflicted with an existing database constraint.",
                request_id=request_id,
            ),
            status=status.HTTP_409_CONFLICT,
        )

    response = drf_exception_handler(exc, context)
    if response is not None:
        if isinstance(exc, DRFValidationError):
            code = "validation_error"
            message = "Validation failed."
            details = response.data
        elif isinstance(exc, Http404):
            code = "not_found"
            message = "Requested resource was not found."
            details = {}
        elif isinstance(exc, APIException):
            code = str(exc.get_codes() if isinstance(exc.get_codes(), str) else exc.default_code)
            raw_detail = response.data.get("detail") if isinstance(response.data, dict) else None
            message = str(raw_detail) if raw_detail else str(exc.default_detail)
            details = response.data if isinstance(response.data, dict) and "detail" not in response.data else {}
        else:
            code = "api_error"
            message = "Request could not be processed."
            details = response.data

        response.data = _format_error_payload(
            code=code,
            message=message,
            details=details,
            request_id=request_id,
        )
        return response

    # Catch-all for unexpected server exceptions: log full traceback internally, return safe 500
    logger.exception("Unhandled server exception [request_id=%s]", request_id)
    return Response(
        _format_error_payload(
            code="internal_server_error",
            message="An unexpected internal error occurred. Please try again later.",
            request_id=request_id,
        ),
        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )
