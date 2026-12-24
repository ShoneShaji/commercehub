"""Order, Checkout, Status History, and State Transition serializers."""

from rest_framework import serializers

from apps.orders.models import Order, OrderItem, OrderStatus, OrderStatusHistory


class OrderItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = OrderItem
        fields = (
            "id",
            "product",
            "product_sku",
            "product_name",
            "category_name",
            "unit_price",
            "quantity",
            "line_total",
        )


class OrderStatusHistorySerializer(serializers.ModelSerializer):
    changed_by_email = serializers.CharField(source="changed_by.email", read_only=True, default="system")

    class Meta:
        model = OrderStatusHistory
        fields = ("id", "from_status", "to_status", "changed_by_email", "reason", "created_at")


class OrderSerializer(serializers.ModelSerializer):
    customer_email = serializers.CharField(source="customer.email", read_only=True)
    customer_name = serializers.CharField(source="customer.full_name", read_only=True)
    items = OrderItemSerializer(many=True, read_only=True)
    status_history = OrderStatusHistorySerializer(many=True, read_only=True)

    class Meta:
        model = Order
        fields = (
            "id",
            "order_number",
            "customer",
            "customer_email",
            "customer_name",
            "status",
            "subtotal",
            "discount_amount",
            "tax_amount",
            "shipping_amount",
            "total_amount",
            "coupon_code",
            "shipping_address_snapshot",
            "billing_address_snapshot",
            "notes",
            "reservation_expires_at",
            "items",
            "status_history",
            "created_at",
            "updated_at",
        )


class InlineAddressSerializer(serializers.Serializer):
    label = serializers.CharField(max_length=64, required=False, default="Shipping")
    recipient_name = serializers.CharField(max_length=150)
    phone = serializers.CharField(max_length=32, required=False, allow_blank=True, default="")
    line1 = serializers.CharField(max_length=255)
    line2 = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    city = serializers.CharField(max_length=100)
    state = serializers.CharField(max_length=100)
    postal_code = serializers.CharField(max_length=32)
    country = serializers.CharField(max_length=64, default="US")


class CheckoutSerializer(serializers.Serializer):
    shipping_address_id = serializers.IntegerField(required=False, allow_null=True)
    shipping_address = InlineAddressSerializer(required=False, allow_null=True)
    billing_address_id = serializers.IntegerField(required=False, allow_null=True)
    billing_address = InlineAddressSerializer(required=False, allow_null=True)
    coupon_code = serializers.CharField(max_length=40, required=False, allow_blank=True, default="")
    notes = serializers.CharField(required=False, allow_blank=True, default="")
    idempotency_key = serializers.CharField(max_length=128, required=False, allow_blank=True, default="")


class CancelOrderSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


class UpdateOrderStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=OrderStatus.choices)
    reason = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
