"""Shopping Cart, CartItem, and Coupon models with server-side validation constraints."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import CheckConstraint, F, Q
from django.utils import timezone

from apps.common.exceptions import CouponValidationError
from apps.common.models import TimestampedModel
from apps.common.utils import quantize_money


class DiscountType(models.TextChoices):
    PERCENTAGE = "PERCENTAGE", "Percentage"
    FIXED = "FIXED", "Fixed Amount"


class Coupon(TimestampedModel):
    """Promotional coupon with validity dates, usage limits, minimum order value, and caps."""

    code = models.CharField(max_length=40, unique=True, db_index=True)
    description = models.CharField(max_length=255, blank=True)
    discount_type = models.CharField(
        max_length=16,
        choices=DiscountType.choices,
        default=DiscountType.PERCENTAGE,
    )
    discount_value = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    min_order_value = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    max_discount_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    valid_from = models.DateTimeField()
    valid_until = models.DateTimeField()
    usage_limit = models.PositiveIntegerField(null=True, blank=True)
    times_used = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            CheckConstraint(
                condition=Q(discount_value__gt=Decimal("0.00")),
                name="chk_coupon_discount_gt_0",
            ),
            CheckConstraint(
                condition=Q(min_order_value__gte=Decimal("0.00")),
                name="chk_coupon_min_order_gte_0",
            ),
            CheckConstraint(
                condition=Q(usage_limit__isnull=True) | Q(times_used__lte=F("usage_limit")),
                name="chk_coupon_times_used_lte_limit",
            ),
            CheckConstraint(
                condition=Q(valid_until__gt=F("valid_from")),
                name="chk_coupon_valid_window",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.code} ({self.discount_type}: {self.discount_value})"

    def clean(self) -> None:
        super().clean()
        if self.code:
            self.code = self.code.strip().upper()
        if self.discount_type == DiscountType.PERCENTAGE and self.discount_value > Decimal("100.00"):
            raise ValidationError({"discount_value": "Percentage discount cannot exceed 100%."})
        if self.valid_from and self.valid_until and self.valid_until <= self.valid_from:
            raise ValidationError({"valid_until": "valid_until must be after valid_from."})

    def save(self, *args, **kwargs) -> None:
        if self.code:
            self.code = self.code.strip().upper()
        self.full_clean()
        super().save(*args, **kwargs)

    def validate_for_subtotal(self, subtotal: Decimal, *, now: datetime | None = None) -> None:
        """Raise CouponValidationError if this coupon cannot be applied to the given subtotal."""
        check_time = now or timezone.now()
        if not self.is_active:
            raise CouponValidationError("This coupon is no longer active.")
        if check_time < self.valid_from:
            raise CouponValidationError("This coupon is not valid yet.")
        if check_time > self.valid_until:
            raise CouponValidationError("This coupon has expired.")
        if self.usage_limit is not None and self.times_used >= self.usage_limit:
            raise CouponValidationError("This coupon has reached its maximum usage limit.")
        if subtotal < self.min_order_value:
            raise CouponValidationError(
                f"Minimum order value of ${self.min_order_value:.2f} is required for coupon {self.code}."
            )

    def calculate_discount(self, subtotal: Decimal) -> Decimal:
        """Calculate the server-side discount amount, capped safely at subtotal."""
        if subtotal <= Decimal("0.00"):
            return Decimal("0.00")
        if self.discount_type == DiscountType.PERCENTAGE:
            raw = subtotal * (self.discount_value / Decimal("100"))
        else:
            raw = self.discount_value

        if self.max_discount_amount is not None:
            raw = min(raw, self.max_discount_amount)

        return quantize_money(min(raw, subtotal))


class Cart(TimestampedModel):
    """Persistent shopping cart owned by a single user."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="cart",
    )
    coupon = models.ForeignKey(
        Coupon,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="carts",
    )

    def __str__(self) -> str:
        return f"Cart<{self.user.email}>"


class CartItem(TimestampedModel):
    """Line item in a user's cart. Price is always read dynamically from Product on the server."""

    cart = models.ForeignKey(Cart, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey("catalog.Product", on_delete=models.CASCADE, related_name="cart_items")
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["cart", "product"], name="uq_cart_product"),
            CheckConstraint(condition=Q(quantity__gt=0), name="chk_cart_item_qty_gt_0"),
        ]

    def __str__(self) -> str:
        return f"CartItem<{self.product.sku} x {self.quantity}>"
