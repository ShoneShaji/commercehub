"""Request correlation ID middleware for structured tracing and debugging."""

from __future__ import annotations

import logging
import time
import uuid
from typing import Callable

from django.http import HttpRequest, HttpResponse

logger = logging.getLogger("apps.request")


class RequestIDMiddleware:
    """
    Attaches a unique X-Request-ID to every request/response and logs slow requests.

    Clients may supply X-Request-ID for distributed tracing; otherwise a UUID4 is generated.
    """

    HEADER_NAME = "HTTP_X_REQUEST_ID"
    RESPONSE_HEADER = "X-Request-ID"

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        request_id = request.META.get(self.HEADER_NAME) or uuid.uuid4().hex
        request.request_id = request_id  # type: ignore[attr-defined]
        start = time.perf_counter()

        response = self.get_response(request)

        duration_ms = (time.perf_counter() - start) * 1000
        response[self.RESPONSE_HEADER] = request_id
        if duration_ms > 500:
            logger.warning(
                "Slow request %s %s status=%s duration_ms=%.1f request_id=%s",
                request.method,
                request.path,
                response.status_code,
                duration_ms,
                request_id,
            )
        return response
