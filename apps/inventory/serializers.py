"""Serializers for Admin Inventory Management and movement audit logs."""

from rest_framework import serializers

from apps.inventory.models import Inventory, InventoryMovement


class InventorySerializer(serializers.ModelSerializer):
    product_id = serializers.IntegerField(source="product.id", read_only=True)
    sku = serializers.CharField(source="product.sku", read_only=True)
    product_name = serializers.CharField(source="product.name", read_only=True)
    product_active = serializers.BooleanField(source="product.is_active", read_only=True)
    available = serializers.IntegerField(read_only=True)
    is_low_stock = serializers.BooleanField(read_only=True)

    class Meta:
        model = Inventory
        fields = (
            "id",
            "product_id",
            "sku",
            "product_name",
            "product_active",
            "on_hand",
            "reserved",
            "available",
            "low_stock_threshold",
            "is_low_stock",
            "updated_at",
        )


class StockAdjustmentSerializer(serializers.Serializer):
    product_id = serializers.IntegerField()
    quantity_delta = serializers.IntegerField(default=0)
    reason = serializers.CharField(max_length=255)
    low_stock_threshold = serializers.IntegerField(required=False, min_value=0)


class InventoryMovementSerializer(serializers.ModelSerializer):
    sku = serializers.CharField(source="inventory.product.sku", read_only=True)
    product_name = serializers.CharField(source="inventory.product.name", read_only=True)
    actor_email = serializers.CharField(source="actor.email", read_only=True, default="system")

    class Meta:
        model = InventoryMovement
        fields = (
            "id",
            "sku",
            "product_name",
            "actor_email",
            "movement_type",
            "quantity_delta",
            "on_hand_before",
            "on_hand_after",
            "reserved_before",
            "reserved_after",
            "reason",
            "reference_type",
            "reference_id",
            "created_at",
        )
