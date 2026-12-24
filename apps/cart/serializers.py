"""Cart and Coupon API serializers."""

from rest_framework import serializers

from apps.cart.models import Coupon


class CartLineSerializer(serializers.Serializer):
    item_id = serializers.IntegerField()
    product_id = serializers.IntegerField()
    sku = serializers.CharField()
    product_name = serializers.CharField()
    unit_price = serializers.DecimalField(max_digits=12, decimal_places=2)
    quantity = serializers.IntegerField()
    line_total = serializers.DecimalField(max_digits=12, decimal_places=2)
    available_stock = serializers.IntegerField()
    is_product_active = serializers.BooleanField()
    image_url = serializers.CharField(allow_blank=True)


class CartSummarySerializer(serializers.Serializer):
    items = CartLineSerializer(many=True)
    item_count = serializers.IntegerField()
    subtotal = serializers.DecimalField(max_digits=12, decimal_places=2)
    discount_amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    tax_amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    shipping_amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    total_amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    coupon_code = serializers.CharField(allow_null=True)
    coupon_warning = serializers.CharField(allow_null=True)


class AddCartItemSerializer(serializers.Serializer):
    product_id = serializers.IntegerField()
    quantity = serializers.IntegerField(min_value=1, default=1)


class UpdateCartItemSerializer(serializers.Serializer):
    quantity = serializers.IntegerField(min_value=0)


class ApplyCouponSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=40)


class CouponSerializer(serializers.ModelSerializer):
    class Meta:
        model = Coupon
        fields = (
            "id",
            "code",
            "description",
            "discount_type",
            "discount_value",
            "min_order_value",
            "max_discount_amount",
            "valid_from",
            "valid_until",
            "usage_limit",
            "times_used",
            "is_active",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "times_used", "created_at", "updated_at")

    def validate(self, attrs: dict) -> dict:
        discount_type = attrs.get("discount_type", getattr(self.instance, "discount_type", "PERCENTAGE"))
        discount_value = attrs.get("discount_value", getattr(self.instance, "discount_value", None))
        valid_from = attrs.get("valid_from", getattr(self.instance, "valid_from", None))
        valid_until = attrs.get("valid_until", getattr(self.instance, "valid_until", None))

        if discount_type == "PERCENTAGE" and discount_value is not None and discount_value > 100:
            raise serializers.ValidationError({"discount_value": "Percentage discount cannot exceed 100."})
        if valid_from and valid_until and valid_until <= valid_from:
            raise serializers.ValidationError({"valid_until": "valid_until must be after valid_from."})
        return attrs
