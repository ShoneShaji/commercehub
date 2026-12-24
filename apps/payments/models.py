"""Payment, Refund, and idempotent WebhookEvent models."""

from __future__ import annotations

import uuid
from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import CheckConstraint, Q

from apps.common.models import TimestampedModel


class PaymentStatus(models.TextChoices):
    INITIATED = "INITIATED", "Initiated"
    PENDING = "PENDING", "Pending"
    SUCCEEDED = "SUCCEEDED", "Succeeded"
    FAILED = "FAILED", "Failed"
    PARTIALLY_REFUNDED = "PARTIALLY_REFUNDED", "Partially Refunded"
    REFUNDED = "REFUNDED", "Refunded"


class RefundStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    SUCCEEDED = "SUCCEEDED", "Succeeded"
    FAILED = "FAILED", "Failed"


def generate_tx_ref() -> str:
    return f"PAY-{uuid.uuid4().hex[:12].upper()}"


def generate_refund_ref() -> str:
    return f"REF-{uuid.uuid4().hex[:12].upper()}"


class Payment(TimestampedModel):
    """Tracks simulated payment gateway transactions separately from Order lifecycle states."""

    order = models.ForeignKey(
        "orders.Order",
        on_delete=models.PROTECT,
        related_name="payments",
    )
    transaction_reference = models.CharField(
        max_length=64,
        unique=True,
        default=generate_tx_ref,
        db_index=True,
    )
    idempotency_key = models.CharField(
        max_length=128,
        null=True,
        blank=True,
    )
    amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    currency = models.CharField(max_length=8, default="USD")
    status = models.CharField(
        max_length=24,
        choices=PaymentStatus.choices,
        default=PaymentStatus.INITIATED,
        db_index=True,
    )
    provider = models.CharField(max_length=32, default="SIMULATED")
    failure_reason = models.CharField(max_length=255, blank=True)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["order", "idempotency_key"],
                condition=Q(idempotency_key__isnull=False) & ~Q(idempotency_key=""),
                name="uq_payment_order_idempotency",
            ),
            CheckConstraint(condition=Q(amount__gte=Decimal("0.00")), name="chk_payment_amount_gte_0"),
        ]
        indexes = [
            models.Index(fields=["order", "-created_at"], name="idx_payment_order_created"),
            models.Index(fields=["status", "-created_at"], name="idx_payment_status_created"),
        ]

    def __str__(self) -> str:
        return f"{self.transaction_reference} ({self.status} ${self.amount})"


class Refund(TimestampedModel):
    """Tracks full or partial refunds independently of order state."""

    payment = models.ForeignKey(Payment, on_delete=models.PROTECT, related_name="refunds")
    order = models.ForeignKey("orders.Order", on_delete=models.PROTECT, related_name="refunds")
    refund_reference = models.CharField(
        max_length=64,
        unique=True,
        default=generate_refund_ref,
        db_index=True,
    )
    amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    status = models.CharField(
        max_length=16,
        choices=RefundStatus.choices,
        default=RefundStatus.SUCCEEDED,
        db_index=True,
    )
    reason = models.CharField(max_length=255)
    initiated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="initiated_refunds",
    )

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            CheckConstraint(condition=Q(amount__gt=Decimal("0.00")), name="chk_refund_amount_gt_0"),
        ]

    def __str__(self) -> str:
        return f"{self.refund_reference} (${self.amount} {self.status})"


class WebhookEvent(models.Model):
    """
    Deduplication ledger for payment gateway webhooks.
    Unique `event_id` ensures repeated deliveries never trigger duplicate payment or stock effects.
    """

    event_id = models.CharField(max_length=128, unique=True, db_index=True)
    event_type = models.CharField(max_length=64, db_index=True)
    payment = models.ForeignKey(
        Payment,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="webhook_events",
    )
    payload = models.JSONField(default=dict)
    signature_verified = models.BooleanField(default=False)
    processed = models.BooleanField(default=False, db_index=True)
    processed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Webhook<{self.event_id}: {self.event_type} processed={self.processed}>"
