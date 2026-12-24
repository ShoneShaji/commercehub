"""Admin-only Inventory Management REST API views."""

from __future__ import annotations

from django.db.models import F
from drf_spectacular.utils import extend_schema
from rest_framework import generics, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import IsAdminOrSuperAdmin
from apps.inventory.models import Inventory, InventoryMovement
from apps.inventory.serializers import (
    InventoryMovementSerializer,
    InventorySerializer,
    StockAdjustmentSerializer,
)
from apps.inventory.services import adjust_stock, release_expired_reservations


@extend_schema(tags=["Admin Inventory"])
class AdminInventoryListView(generics.ListAPIView):
    """List inventory status across all products (Admin/Super Admin only)."""

    serializer_class = InventorySerializer
    permission_classes = [IsAdminOrSuperAdmin]
    search_fields = ["product__sku", "product__name"]
    ordering_fields = ["on_hand", "reserved", "updated_at", "product__name"]
    ordering = ["product__name"]

    def get_queryset(self):
        return Inventory.objects.select_related("product", "product__category")


@extend_schema(tags=["Admin Inventory"])
class AdminLowStockListView(generics.ListAPIView):
    """List products whose available stock (on_hand - reserved) is at or below threshold."""

    serializer_class = InventorySerializer
    permission_classes = [IsAdminOrSuperAdmin]

    def get_queryset(self):
        return (
            Inventory.objects.select_related("product")
            .filter(product__is_active=True)
            .annotate(available_calc=F("on_hand") - F("reserved"))
            .filter(available_calc__lte=F("low_stock_threshold"))
            .order_by("available_calc", "product__name")
        )


@extend_schema(tags=["Admin Inventory"])
class AdminStockAdjustView(APIView):
    """Adjust on-hand stock or low-stock threshold atomically with audit trail."""

    permission_classes = [IsAdminOrSuperAdmin]

    @extend_schema(request=StockAdjustmentSerializer, responses={200: InventorySerializer})
    def post(self, request: Request) -> Response:
        serializer = StockAdjustmentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        inventory = adjust_stock(
            product_id=data["product_id"],
            quantity_delta=data["quantity_delta"],
            reason=data["reason"],
            actor=request.user,
            low_stock_threshold=data.get("low_stock_threshold"),
        )
        return Response(InventorySerializer(inventory).data, status=status.HTTP_200_OK)


@extend_schema(tags=["Admin Inventory"])
class AdminInventoryMovementListView(generics.ListAPIView):
    """Paginated inventory movement audit history."""

    serializer_class = InventoryMovementSerializer
    permission_classes = [IsAdminOrSuperAdmin]
    filterset_fields = ["movement_type", "inventory__product_id"]
    search_fields = ["inventory__product__sku", "reason", "reference_id"]
    ordering_fields = ["created_at"]

    def get_queryset(self):
        return InventoryMovement.objects.select_related("inventory__product", "actor")


@extend_schema(tags=["Admin Inventory"])
class AdminReleaseExpiredReservationsView(APIView):
    """Trigger immediate release of expired checkout stock reservations."""

    permission_classes = [IsAdminOrSuperAdmin]

    @extend_schema(request=None, responses={200: dict})
    def post(self, request: Request) -> Response:
        released = release_expired_reservations()
        return Response({"released_reservations": released}, status=status.HTTP_200_OK)
