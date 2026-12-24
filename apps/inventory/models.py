"""
Transactional Inventory, StockReservation, and immutable InventoryMovement audit ledger.

Database-level CheckConstraints enforce:
    on_hand >= 0
    reserved >= 0
    reserved <= on_hand
so overselling is impossible even beneath the application layer.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.db.models import CheckConstraint, F, Q

from apps.common.models import TimestampedModel


class Inventory(TimestampedModel):
    """Per-product real-time stock record tracking on-hand, reserved, and available stock."""

    product = models.OneToOneField(
        "catalog.Product",
        on_delete=models.CASCADE,
        related_name="inventory",
    )
    on_hand = models.IntegerField(default=0)
    reserved = models.IntegerField(default=0)
    low_stock_threshold = models.PositiveIntegerField(default=5)

    class Meta:
        verbose_name_plural = "inventories"
        constraints = [
            CheckConstraint(condition=Q(on_hand__gte=0), name="chk_inventory_on_hand_gte_0"),
            CheckConstraint(condition=Q(reserved__gte=0), name="chk_inventory_reserved_gte_0"),
            CheckConstraint(
                condition=Q(reserved__lte=F("on_hand")),
                name="chk_inventory_reserved_lte_on_hand",
            ),
        ]
        indexes = [
            models.Index(fields=["on_hand", "reserved"], name="idx_inv_onhand_reserved"),
        ]

    def __str__(self) -> str:
        return f"Inventory<{self.product.sku}: on_hand={self.on_hand}, reserved={self.reserved}>"

    @property
    def available(self) -> int:
        return max(0, self.on_hand - self.reserved)

    @property
    def is_low_stock(self) -> bool:
        return self.available <= self.low_stock_threshold


class MovementType(models.TextChoices):
    ADJUSTMENT_ADD = "ADJUSTMENT_ADD", "Manual Stock Addition"
    ADJUSTMENT_REMOVE = "ADJUSTMENT_REMOVE", "Manual Stock Removal"
    RESERVATION = "RESERVATION", "Checkout Stock Reservation"
    RESERVATION_RELEASE = "RESERVATION_RELEASE", "Reservation Released"
    RESERVATION_EXPIRED = "RESERVATION_EXPIRED", "Reservation Expired"
    SALE_DEDUCTION = "SALE_DEDUCTION", "Order Paid Deduction"
    REFUND_RESTOCK = "REFUND_RESTOCK", "Refund Restock"


class InventoryMovement(models.Model):
    """Append-only audit log of every stock change with actor, timestamp, reason, and balances."""

    inventory = models.ForeignKey(
        Inventory,
        on_delete=models.PROTECT,
        related_name="movements",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="inventory_movements",
    )
    movement_type = models.CharField(max_length=32, choices=MovementType.choices, db_index=True)
    quantity_delta = models.IntegerField()
    on_hand_before = models.IntegerField()
    on_hand_after = models.IntegerField()
    reserved_before = models.IntegerField()
    reserved_after = models.IntegerField()
    reason = models.CharField(max_length=255)
    reference_type = models.CharField(max_length=50, blank=True)
    reference_id = models.CharField(max_length=64, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["inventory", "-created_at"], name="idx_inv_mov_inv_created"),
            models.Index(fields=["movement_type", "-created_at"], name="idx_inv_mov_type_created"),
        ]

    def __str__(self) -> str:
        return f"{self.movement_type} ({self.quantity_delta:+d}) on {self.inventory_id}"


class ReservationStatus(models.TextChoices):
    ACTIVE = "ACTIVE", "Active"
    COMMITTED = "COMMITTED", "Committed"
    RELEASED = "RELEASED", "Released"
    EXPIRED = "EXPIRED", "Expired"


class StockReservation(TimestampedModel):
    """
    Tracks reserved inventory per order-item so release on cancellation, payment failure,
    or expiry is guaranteed to execute AT MOST ONCE.
    """

    order = models.ForeignKey(
        "orders.Order",
        on_delete=models.CASCADE,
        related_name="reservations",
    )
    inventory = models.ForeignKey(
        Inventory,
        on_delete=models.PROTECT,
        related_name="reservations",
    )
    quantity = models.PositiveIntegerField()
    status = models.CharField(
        max_length=16,
        choices=ReservationStatus.choices,
        default=ReservationStatus.ACTIVE,
        db_index=True,
    )
    expires_at = models.DateTimeField(db_index=True)
    released_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["order", "inventory"],
                name="uq_reservation_order_inventory",
            ),
            CheckConstraint(condition=Q(quantity__gt=0), name="chk_reservation_qty_gt_0"),
        ]
        indexes = [
            models.Index(fields=["status", "expires_at"], name="idx_res_status_expires"),
        ]

    def __str__(self) -> str:
        return f"Reservation<{self.order_id}:{self.inventory_id} qty={self.quantity} {self.status}>"
