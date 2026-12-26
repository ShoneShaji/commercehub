"""Payment initiation, simulated gateway callback, HMAC-signed webhook, and refund API views."""

from __future__ import annotations

import json

from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import IsAdminOrSuperAdmin, IsOwnerOrAdmin
from apps.common.exceptions import PaymentProcessingError
from apps.payments.models import Payment
from apps.payments.serializers import (
    CreateRefundSerializer,
    InitiatePaymentSerializer,
    PaymentSerializer,
    PaymentWebhookSerializer,
    RefundSerializer,
    SimulatePaymentSerializer,
)
from apps.payments.services import (
    create_refund,
    initiate_payment,
    process_payment_webhook,
    simulate_gateway_callback,
)


@extend_schema(tags=["Payments"])
class PaymentViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Payment history and simulated gateway actions.
    Customers see only payments for their own orders; Admins see all payments.
    """

    serializer_class = PaymentSerializer
    permission_classes = [IsAuthenticated, IsOwnerOrAdmin]
    filterset_fields = ["status", "provider", "order"]
    search_fields = ["transaction_reference", "order__order_number", "order__customer__email"]
    ordering_fields = ["created_at", "amount", "status"]
    ordering = ["-created_at"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Payment.objects.none()
        qs = Payment.objects.select_related("order", "order__customer").prefetch_related("refunds__initiated_by")
        if not self.request.user.is_admin_role:
            qs = qs.filter(order__customer=self.request.user)
        return qs

    @extend_schema(request=SimulatePaymentSerializer, responses={200: dict})
    @action(detail=True, methods=["post"])
    def simulate(self, request: Request, pk: str | None = None) -> Response:
        """Trigger a simulated gateway success/failure callback via the signed webhook pipeline."""
        payment = self.get_object()
        serializer = SimulatePaymentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        event, newly_processed = simulate_gateway_callback(
            payment=payment,
            outcome=data["outcome"],
            event_id=data.get("event_id") or None,
            failure_reason=data.get("failure_reason", ""),
        )
        payment.refresh_from_db()
        payment = (
            Payment.objects.select_related("order", "order__customer")
            .prefetch_related("refunds__initiated_by")
            .get(pk=payment.pk)
        )
        return Response(
            {
                "event_id": event.event_id,
                "newly_processed": newly_processed,
                "already_processed": not newly_processed,
                "payment": PaymentSerializer(payment).data,
            },
            status=status.HTTP_200_OK,
        )

    @extend_schema(request=CreateRefundSerializer, responses={201: RefundSerializer})
    @action(
        detail=True,
        methods=["post"],
        permission_classes=[IsAdminOrSuperAdmin],
    )
    def refund(self, request: Request, pk: str | None = None) -> Response:
        payment = self.get_object()
        serializer = CreateRefundSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        refund = create_refund(
            payment_id=payment.id,
            amount=serializer.validated_data.get("amount"),
            reason=serializer.validated_data["reason"],
            actor=request.user,
        )
        return Response(RefundSerializer(refund).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["Payments"])
class InitiatePaymentView(APIView):
    """Idempotently initiate a payment for a PENDING order."""

    permission_classes = [IsAuthenticated]

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="Idempotency-Key",
                type=str,
                location=OpenApiParameter.HEADER,
                required=False,
            )
        ],
        request=InitiatePaymentSerializer,
        responses={201: PaymentSerializer, 200: PaymentSerializer},
    )
    def post(self, request: Request) -> Response:
        serializer = InitiatePaymentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        header_key = request.headers.get("Idempotency-Key", "").strip()
        key = header_key or data.get("idempotency_key", "").strip() or None

        payment, created = initiate_payment(
            order_id=data["order_id"],
            user=request.user,
            idempotency_key=key,
            payment_method=data.get("payment_method", "SIMULATED_CARD"),
        )
        payment = (
            Payment.objects.select_related("order", "order__customer")
            .prefetch_related("refunds__initiated_by")
            .get(pk=payment.pk)
        )
        resp = Response(
            PaymentSerializer(payment).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )
        if not created:
            resp["X-Idempotent-Replay"] = "true"
        return resp


@extend_schema(tags=["Payments"])
class PaymentWebhookView(APIView):
    """
    Idempotent, HMAC-SHA256 verified payment gateway webhook receiver.

    Requires header `X-CommerceHub-Signature: <hex hmac-sha256 of raw JSON body>`.
    Repeated deliveries of the same `event_id` safely return 200 with `already_processed: true`
    and never duplicate payment or inventory transitions.
    """

    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="X-CommerceHub-Signature",
                type=str,
                location=OpenApiParameter.HEADER,
                required=True,
                description="Hex-encoded HMAC-SHA256 signature of the raw request body.",
            )
        ],
        request=PaymentWebhookSerializer,
        responses={200: dict},
    )
    def post(self, request: Request) -> Response:
        raw_body = request.body
        signature = request.headers.get("X-CommerceHub-Signature", "")
        try:
            payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except (ValueError, UnicodeDecodeError) as exc:
            raise PaymentProcessingError("Malformed JSON webhook body.") from exc

        event, newly_processed = process_payment_webhook(
            raw_body=raw_body,
            signature=signature,
            payload=payload,
        )
        metadata = (event.payment.metadata or {}) if event.payment else {}
        return Response(
            {
                "event_id": event.event_id,
                "event_type": event.event_type,
                "newly_processed": newly_processed,
                "already_processed": not newly_processed,
                "late_payment_compensated": bool(metadata.get("late_payment_compensated", False)),
                "compensation_refund_reference": metadata.get("compensation_refund_reference"),
            },
            status=status.HTTP_200_OK,
        )
