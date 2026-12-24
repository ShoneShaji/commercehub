"""Checkout and Order Management REST API views with strict customer isolation."""

from __future__ import annotations

from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import IsAdminOrSuperAdmin, IsOwnerOrAdmin
from apps.orders.models import Order
from apps.orders.serializers import (
    CancelOrderSerializer,
    CheckoutSerializer,
    OrderSerializer,
    UpdateOrderStatusSerializer,
)
from apps.orders.services import cancel_order, checkout_cart, transition_order_status


@extend_schema(tags=["Checkout & Orders"])
class CheckoutView(APIView):
    """
    Idempotent checkout endpoint.

    Pass `Idempotency-Key` HTTP header (or `idempotency_key` in body) so retries
    never create duplicate orders or double-reserve inventory.
    """

    permission_classes = [IsAuthenticated]

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="Idempotency-Key",
                type=str,
                location=OpenApiParameter.HEADER,
                required=False,
                description="Client-generated idempotency key to prevent duplicate orders.",
            )
        ],
        request=CheckoutSerializer,
        responses={201: OrderSerializer, 200: OrderSerializer},
    )
    def post(self, request: Request) -> Response:
        serializer = CheckoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        header_key = request.headers.get("Idempotency-Key", "").strip()
        idempotency_key = header_key or data.get("idempotency_key", "").strip() or None

        order, created = checkout_cart(
            user=request.user,
            shipping_address_id=data.get("shipping_address_id"),
            shipping_address=data.get("shipping_address"),
            billing_address_id=data.get("billing_address_id"),
            billing_address=data.get("billing_address"),
            coupon_code=data.get("coupon_code"),
            notes=data.get("notes", ""),
            idempotency_key=idempotency_key,
        )
        # Re-fetch with prefetches for zero N+1 serialization
        order = (
            Order.objects.select_related("customer")
            .prefetch_related("items", "status_history__changed_by")
            .get(pk=order.pk)
        )
        response = Response(
            OrderSerializer(order).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )
        if not created:
            response["X-Idempotent-Replay"] = "true"
        return response


@extend_schema(tags=["Checkout & Orders"])
class OrderViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Order listing, detail, cancellation, and admin status transitions.
    Customers strictly see only their own orders; Admins can inspect and manage all orders.
    """

    serializer_class = OrderSerializer
    permission_classes = [IsAuthenticated, IsOwnerOrAdmin]
    filterset_fields = ["status"]
    search_fields = ["order_number", "customer__email", "customer__full_name"]
    ordering_fields = ["created_at", "total_amount", "status"]
    ordering = ["-created_at"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Order.objects.none()
        qs = Order.objects.select_related("customer").prefetch_related(
            "items",
            "status_history__changed_by",
        )
        if not self.request.user.is_admin_role:
            qs = qs.filter(customer=self.request.user)
        return qs

    @extend_schema(request=CancelOrderSerializer, responses={200: OrderSerializer})
    @action(detail=True, methods=["post"])
    def cancel(self, request: Request, pk: str | None = None) -> Response:
        order = self.get_object()
        serializer = CancelOrderSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        updated = cancel_order(
            order_id=order.id,
            actor=request.user,
            reason=serializer.validated_data.get("reason", ""),
        )
        updated = (
            Order.objects.select_related("customer")
            .prefetch_related("items", "status_history__changed_by")
            .get(pk=updated.pk)
        )
        return Response(OrderSerializer(updated).data)

    @extend_schema(request=UpdateOrderStatusSerializer, responses={200: OrderSerializer})
    @action(
        detail=True,
        methods=["post", "patch"],
        url_path="status",
        permission_classes=[IsAdminOrSuperAdmin],
    )
    def update_status(self, request: Request, pk: str | None = None) -> Response:
        order = self.get_object()
        serializer = UpdateOrderStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        updated = transition_order_status(
            order_id=order.id,
            new_status=serializer.validated_data["status"],
            actor=request.user,
            reason=serializer.validated_data.get("reason", ""),
        )
        updated = (
            Order.objects.select_related("customer")
            .prefetch_related("items", "status_history__changed_by")
            .get(pk=updated.pk)
        )
        return Response(OrderSerializer(updated).data)
