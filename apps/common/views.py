"""Health check endpoint verifying both application liveness and PostgreSQL connectivity."""

from __future__ import annotations

from django.db import DatabaseError, connection
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView


class HealthCheckView(APIView):
    """Returns 200 when the app and database are reachable; 503 if DB fails."""

    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(
        tags=["Health"],
        summary="Application and database health check",
        responses={200: dict, 503: dict},
    )
    def get(self, request: Request) -> Response:
        db_ok = True
        db_vendor = connection.vendor
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()
        except DatabaseError:
            db_ok = False

        payload = {
            "status": "healthy" if db_ok else "unhealthy",
            "database": {
                "connected": db_ok,
                "vendor": db_vendor,
            },
            "timestamp": timezone.now().isoformat(),
        }
        http_status = status.HTTP_200_OK if db_ok else status.HTTP_503_SERVICE_UNAVAILABLE
        return Response(payload, status=http_status)
