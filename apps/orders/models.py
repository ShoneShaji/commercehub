"""Order, immutable OrderItem snapshots, and OrderStatusHistory models."""

from __future__ import annotations

import uuid
from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import CheckConstraint, Q
from django.utils import timezone

from apps.common.models import TimestampedModel


class OrderStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    CONFIRMED = "CONFIRMED", "Confirmed"
    PROCESSING = "PROCESSING", "Processing"
    SHIPPED = "SHIPPED", "Shipped"
    DELIVERED = "DELIVERED", "Delivered"
    CANCELLED = "CANCELLED", "Cancelled"
    PAYMENT_FAILED = "PAYMENT_FAILED", "Payment Failed"
    REFUNDED = "REFUNDED", "Refunded"


def generate_order_number() -> str:
    date_part = timezone.now().strftime("%Y%m%d")
    random_part = uuid.uuid4().hex[:8].upper()
    return f"CH-{date_part}-{random_part}"


class Order(TimestampedModel):
    """
    Customer order with immutable pricing/address snapshots and idempotency protection.
    """

    order_number = models.CharField(
        max_length=32,
        unique=True,
        default=generate_order_number,
        db_index=True,
    )
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="orders",
    )
    status = models.CharField(
        max_length=20,
        choices=OrderStatus.choices,
        default=OrderStatus.PENDING,
        db_index=True,
    )
    subtotal = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    discount_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    tax_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    shipping_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    total_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    coupon = models.ForeignKey(
        "cart.Coupon",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="orders",
    )
    coupon_code = models.CharField(max_length=40, blank=True)
    shipping_address_snapshot = models.JSONField()
    billing_address_snapshot = models.JSONField()
    notes = models.TextField(blank=True)
    idempotency_key = models.CharField(max_length=128, null=True, blank=True)
    idempotency_payload_hash = models.CharField(max_length=64, blank=True)
    reservation_expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["customer", "idempotency_key"],
                condition=Q(idempotency_key__isnull=False) & ~Q(idempotency_key=""),
                name="uq_order_customer_idempotency",
            ),
            CheckConstraint(condition=Q(total_amount__gte=Decimal("0.00")), name="chk_order_total_gte_0"),
        ]
        indexes = [
            models.Index(fields=["status", "-created_at"], name="idx_order_status_created"),
            models.Index(fields=["customer", "-created_at"], name="idx_order_cust_created"),
            models.Index(fields=["-created_at"], name="idx_order_created_desc"),
        ]

    def __str__(self) -> str:
        return f"{self.order_number} ({self.status})"


class OrderItem(models.Model):
    """
    Immutable line-item snapshot. Even if a Product's price changes or the Product is
    deactivated/removed later, historical order records remain untouched.
    """

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey(
        "catalog.Product",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="order_items",
    )
    product_sku = models.CharField(max_length=64)
    product_name = models.CharField(max_length=200)
    category_name = models.CharField(max_length=120, blank=True)
    unit_price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    line_total = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
    )

    class Meta:
        ordering = ["id"]
        constraints = [
            CheckConstraint(condition=Q(quantity__gt=0), name="chk_order_item_qty_gt_0"),
            CheckConstraint(condition=Q(unit_price__gte=Decimal("0.00")), name="chk_order_item_price_gte_0"),
        ]
        indexes = [
            models.Index(fields=["product", "order"], name="idx_order_item_prod_order"),
            models.Index(fields=["category_name"], name="idx_order_item_cat_name"),
        ]

    def __str__(self) -> str:
        return f"{self.product_sku} x {self.quantity} @ {self.unit_price}"


class OrderStatusHistory(models.Model):
    """Audit trail of every order status change with actor, timestamp, and reason."""

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="status_history")
    from_status = models.CharField(max_length=20, blank=True)
    to_status = models.CharField(max_length=20, choices=OrderStatus.choices)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="order_status_changes",
    )
    reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["created_at", "id"]
        verbose_name_plural = "order status histories"
        indexes = [
            models.Index(fields=["order", "created_at"], name="idx_order_hist_order_created"),
        ]

    def __str__(self) -> str:
        return f"{self.order.order_number}: {self.from_status or 'NEW'} -> {self.to_status}"
