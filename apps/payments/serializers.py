"""Payment, Refund, and Webhook serializers."""

from decimal import Decimal

from rest_framework import serializers

from apps.payments.models import Payment, Refund


class RefundSerializer(serializers.ModelSerializer):
    initiated_by_email = serializers.CharField(source="initiated_by.email", read_only=True, default="system")

    class Meta:
        model = Refund
        fields = (
            "id",
            "refund_reference",
            "payment",
            "order",
            "amount",
            "status",
            "reason",
            "initiated_by_email",
            "created_at",
        )


class PaymentSerializer(serializers.ModelSerializer):
    order_number = serializers.CharField(source="order.order_number", read_only=True)
    order_status = serializers.CharField(source="order.status", read_only=True)
    customer_email = serializers.CharField(source="order.customer.email", read_only=True)
    refunds = RefundSerializer(many=True, read_only=True)

    class Meta:
        model = Payment
        fields = (
            "id",
            "order",
            "order_number",
            "order_status",
            "customer_email",
            "transaction_reference",
            "amount",
            "currency",
            "status",
            "provider",
            "failure_reason",
            "metadata",
            "refunds",
            "created_at",
            "updated_at",
        )


class InitiatePaymentSerializer(serializers.Serializer):
    order_id = serializers.IntegerField()
    payment_method = serializers.CharField(max_length=40, required=False, default="SIMULATED_CARD")
    idempotency_key = serializers.CharField(max_length=128, required=False, allow_blank=True, default="")


class SimulatePaymentSerializer(serializers.Serializer):
    outcome = serializers.ChoiceField(choices=["success", "failure"])
    event_id = serializers.CharField(max_length=128, required=False, allow_blank=True, default="")
    failure_reason = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


class CreateRefundSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, required=False, allow_null=True)
    reason = serializers.CharField(max_length=255)


class PaymentWebhookSerializer(serializers.Serializer):
    event_id = serializers.CharField(max_length=128)
    event_type = serializers.ChoiceField(choices=["payment.succeeded", "payment.failed"])
    transaction_reference = serializers.CharField(max_length=64)
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.00"))
    currency = serializers.CharField(min_length=3, max_length=3)
    failure_reason = serializers.CharField(max_length=255, required=False, allow_blank=True)
