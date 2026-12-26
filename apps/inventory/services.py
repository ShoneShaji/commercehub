"""
Concurrency-safe Inventory Service Layer.

Concurrency Strategy (PostgreSQL):
1. All stock mutations run inside `transaction.atomic()`.
2. Row-level locks (`SELECT ... FOR UPDATE`) are acquired via `locked_inventories()`
   in deterministic ascending `product_id` order to eliminate AB-BA deadlocks across
   concurrent multi-item checkouts.
3. Conditional atomic SQL updates (`UPDATE ... WHERE (on_hand - reserved) >= qty`)
   and PostgreSQL `CheckConstraint(reserved <= on_hand)` act as defense-in-depth so
   overselling is impossible even under read-committed concurrency.
4. `StockReservation` rows transition atomically from ACTIVE -> COMMITTED/RELEASED/EXPIRED
   under `SELECT ... FOR UPDATE`, guaranteeing stock is released AT MOST ONCE on duplicate
   cancellations, repeated failed payment webhooks, or expiry sweeps.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import timedelta
from typing import TYPE_CHECKING, Iterable, Iterator, Sequence

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from apps.common.exceptions import CommerceHubError, InsufficientStockError
from apps.common.utils import log_execution
from apps.inventory.models import (
    Inventory,
    InventoryMovement,
    MovementType,
    ReservationStatus,
    StockReservation,
)

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.orders.models import Order


@contextmanager
def locked_inventories(product_ids: Iterable[int]) -> Iterator[dict[int, Inventory]]:
    """
    Acquire row-level FOR UPDATE locks on Inventory records in sorted product_id order.
    Must be invoked inside an active `transaction.atomic()` block.
    """
    sorted_ids = sorted(set(product_ids))
    if not sorted_ids:
        yield {}
        return
    rows = list(
        Inventory.objects.select_for_update(of=("self",))
        .select_related("product")
        .filter(product_id__in=sorted_ids)
        .order_by("product_id")
    )
    yield {inv.product_id: inv for inv in rows}


def _record_movement(
    *,
    inventory: Inventory,
    movement_type: str,
    quantity_delta: int,
    on_hand_before: int,
    reserved_before: int,
    reason: str,
    actor: User | None = None,
    reference_type: str = "",
    reference_id: str = "",
) -> InventoryMovement:
    return InventoryMovement.objects.create(
        inventory=inventory,
        actor=actor,
        movement_type=movement_type,
        quantity_delta=quantity_delta,
        on_hand_before=on_hand_before,
        on_hand_after=inventory.on_hand,
        reserved_before=reserved_before,
        reserved_after=inventory.reserved,
        reason=reason,
        reference_type=reference_type,
        reference_id=str(reference_id) if reference_id else "",
    )


@log_execution("inventory.adjust_stock")
@transaction.atomic
def adjust_stock(
    *,
    product_id: int,
    quantity_delta: int,
    reason: str,
    actor: User | None = None,
    low_stock_threshold: int | None = None,
) -> Inventory:
    """
    Admin stock addition/removal.

    Locks the inventory row so concurrent checkouts serialize cleanly.
    Prevents reducing `on_hand` below currently `reserved` stock.
    """
    if quantity_delta == 0 and low_stock_threshold is None:
        raise CommerceHubError("quantity_delta must be non-zero or low_stock_threshold must be provided.")
    if not reason or not reason.strip():
        raise CommerceHubError("A reason is required for every inventory adjustment.")

    with locked_inventories([product_id]) as inv_map:
        inventory = inv_map.get(product_id)
        if inventory is None:
            raise CommerceHubError(f"Inventory record not found for product {product_id}.", status_code=404)

        on_hand_before = inventory.on_hand
        reserved_before = inventory.reserved
        new_on_hand = on_hand_before + quantity_delta

        if new_on_hand < 0:
            raise InsufficientStockError(
                f"Cannot reduce on-hand stock below 0 (current on_hand={on_hand_before})."
            )
        if new_on_hand < reserved_before:
            raise InsufficientStockError(
                f"Cannot reduce on-hand stock to {new_on_hand} while {reserved_before} unit(s) "
                f"are actively reserved for pending checkouts.",
                details={
                    "sku": inventory.product.sku,
                    "on_hand": on_hand_before,
                    "reserved": reserved_before,
                    "requested_delta": quantity_delta,
                },
            )

        update_fields = ["updated_at"]
        if quantity_delta != 0:
            inventory.on_hand = new_on_hand
            update_fields.append("on_hand")
        if low_stock_threshold is not None:
            inventory.low_stock_threshold = low_stock_threshold
            update_fields.append("low_stock_threshold")

        inventory.save(update_fields=update_fields)

        if quantity_delta != 0:
            movement_type = (
                MovementType.ADJUSTMENT_ADD if quantity_delta > 0 else MovementType.ADJUSTMENT_REMOVE
            )
            _record_movement(
                inventory=inventory,
                movement_type=movement_type,
                quantity_delta=quantity_delta,
                on_hand_before=on_hand_before,
                reserved_before=reserved_before,
                reason=reason.strip(),
                actor=actor,
                reference_type="ADMIN_ADJUSTMENT",
                reference_id=str(inventory.product_id),
            )

    return inventory


@log_execution("inventory.reserve_stock_for_order")
def reserve_stock_for_order(
    *,
    order: Order,
    items: Sequence[tuple[int, int]],
    actor: User | None = None,
    ttl_minutes: int | None = None,
) -> list[StockReservation]:
    """
    Reserve inventory for an order's line items.
    MUST be called inside an outer `transaction.atomic()` block (checkout).

    1. Opportunistically sweeps any expired reservations for the target products.
    2. Locks inventory rows in deterministic product_id order (`SELECT ... FOR UPDATE`).
    3. Verifies every item has `available >= quantity` before mutating any row.
    4. Increments `reserved`, creates `StockReservation`, and records `InventoryMovement`.
    """
    if not items:
        return []

    ttl = ttl_minutes or settings.COMMERCE_RESERVATION_TTL_MINUTES
    expires_at = timezone.now() + timedelta(minutes=ttl)
    product_ids = [pid for pid, _ in items]

    # Reclaim expired holds on these products before checking availability
    release_expired_reservations(product_ids=product_ids)

    reservations: list[StockReservation] = []
    with locked_inventories(product_ids) as inv_map:
        # Phase 1: Validate all requested quantities before mutating any row
        shortages: list[dict[str, object]] = []
        for product_id, qty in items:
            inventory = inv_map.get(product_id)
            if inventory is None:
                shortages.append({"product_id": product_id, "requested": qty, "available": 0})
                continue
            if inventory.available < qty:
                shortages.append(
                    {
                        "product_id": product_id,
                        "sku": inventory.product.sku,
                        "product_name": inventory.product.name,
                        "requested": qty,
                        "available": inventory.available,
                    }
                )
        if shortages:
            first = shortages[0]
            raise InsufficientStockError(
                f"Insufficient available stock for {first.get('sku', first['product_id'])}: "
                f"requested {first['requested']}, available {first['available']}.",
                details={"shortages": shortages},
            )

        # Phase 2: Conditional update + reservation creation + audit trail
        for product_id, qty in sorted(items, key=lambda pair: pair[0]):
            inventory = inv_map[product_id]
            on_hand_before = inventory.on_hand
            reserved_before = inventory.reserved

            updated = Inventory.objects.filter(
                pk=inventory.pk,
                on_hand__gte=F("reserved") + qty,
            ).update(reserved=F("reserved") + qty, updated_at=timezone.now())

            if updated != 1:
                raise InsufficientStockError(
                    f"Concurrent stock contention prevented reserving {qty} unit(s) of {inventory.product.sku}."
                )

            inventory.refresh_from_db(fields=["on_hand", "reserved", "updated_at"])

            res = StockReservation.objects.create(
                order=order,
                inventory=inventory,
                quantity=qty,
                status=ReservationStatus.ACTIVE,
                expires_at=expires_at,
            )
            reservations.append(res)

            _record_movement(
                inventory=inventory,
                movement_type=MovementType.RESERVATION,
                quantity_delta=qty,
                on_hand_before=on_hand_before,
                reserved_before=reserved_before,
                reason=f"Reserved for order {order.order_number}",
                actor=actor,
                reference_type="ORDER",
                reference_id=order.order_number,
            )

    return reservations


@log_execution("inventory.commit_order_reservations")
@transaction.atomic
def commit_order_reservations(*, order: Order, actor: User | None = None) -> int:
    """
    Convert ACTIVE reservations into committed deductions on payment success.
    Decrements both `on_hand` and `reserved`. Idempotent if already committed.
    """
    active_reservations = list(
        StockReservation.objects.select_for_update(of=("self",))
        .select_related("inventory__product")
        .filter(order=order, status=ReservationStatus.ACTIVE)
        .order_by("inventory__product_id")
    )
    if not active_reservations:
        return 0

    product_ids = [r.inventory.product_id for r in active_reservations]
    committed_count = 0

    with locked_inventories(product_ids) as inv_map:
        for res in active_reservations:
            inventory = inv_map[res.inventory.product_id]
            on_hand_before = inventory.on_hand
            reserved_before = inventory.reserved

            Inventory.objects.filter(pk=inventory.pk).update(
                on_hand=F("on_hand") - res.quantity,
                reserved=F("reserved") - res.quantity,
                updated_at=timezone.now(),
            )
            inventory.refresh_from_db(fields=["on_hand", "reserved", "updated_at"])

            res.status = ReservationStatus.COMMITTED
            res.save(update_fields=["status", "updated_at"])
            committed_count += 1

            _record_movement(
                inventory=inventory,
                movement_type=MovementType.SALE_DEDUCTION,
                quantity_delta=-res.quantity,
                on_hand_before=on_hand_before,
                reserved_before=reserved_before,
                reason=f"Payment confirmed for order {order.order_number}",
                actor=actor,
                reference_type="ORDER",
                reference_id=order.order_number,
            )

    return committed_count


@log_execution("inventory.release_order_reservations")
@transaction.atomic
def release_order_reservations(
    *,
    order: Order,
    reason: str,
    actor: User | None = None,
    target_status: str = ReservationStatus.RELEASED,
) -> int:
    """
    Release ACTIVE reservations for an order (on cancellation, payment failure, or expiry).

    Idempotency guarantee:
    Locks reservation rows (`SELECT ... FOR UPDATE`) and filters to `status=ACTIVE`.
    A second call (sequential or concurrent) sees zero ACTIVE reservations and returns 0,
    so stock is released EXACTLY ONCE.
    """
    active_reservations = list(
        StockReservation.objects.select_for_update(of=("self",))
        .select_related("inventory__product")
        .filter(order=order, status=ReservationStatus.ACTIVE)
        .order_by("inventory__product_id")
    )
    if not active_reservations:
        return 0

    now = timezone.now()
    product_ids = [r.inventory.product_id for r in active_reservations]
    movement_type = (
        MovementType.RESERVATION_EXPIRED
        if target_status == ReservationStatus.EXPIRED
        else MovementType.RESERVATION_RELEASE
    )
    released_count = 0

    with locked_inventories(product_ids) as inv_map:
        for res in active_reservations:
            inventory = inv_map[res.inventory.product_id]
            on_hand_before = inventory.on_hand
            reserved_before = inventory.reserved

            Inventory.objects.filter(pk=inventory.pk, reserved__gte=res.quantity).update(
                reserved=F("reserved") - res.quantity,
                updated_at=now,
            )
            inventory.refresh_from_db(fields=["on_hand", "reserved", "updated_at"])

            res.status = target_status
            res.released_at = now
            res.save(update_fields=["status", "released_at", "updated_at"])
            released_count += 1

            _record_movement(
                inventory=inventory,
                movement_type=movement_type,
                quantity_delta=-res.quantity,
                on_hand_before=on_hand_before,
                reserved_before=reserved_before,
                reason=reason,
                actor=actor,
                reference_type="ORDER",
                reference_id=order.order_number,
            )

    return released_count


@log_execution("inventory.restock_committed_order")
@transaction.atomic
def restock_committed_order(*, order: Order, reason: str, actor: User | None = None) -> int:
    """
    Restock items for a CONFIRMED order that is cancelled before shipment/dispatch.
    Transitions COMMITTED reservations -> RELEASED once and increments `on_hand`.
    """
    committed_reservations = list(
        StockReservation.objects.select_for_update(of=("self",))
        .select_related("inventory__product")
        .filter(order=order, status=ReservationStatus.COMMITTED)
        .order_by("inventory__product_id")
    )
    if not committed_reservations:
        return 0

    now = timezone.now()
    product_ids = [r.inventory.product_id for r in committed_reservations]
    restocked = 0

    with locked_inventories(product_ids) as inv_map:
        for res in committed_reservations:
            inventory = inv_map[res.inventory.product_id]
            on_hand_before = inventory.on_hand
            reserved_before = inventory.reserved

            Inventory.objects.filter(pk=inventory.pk).update(
                on_hand=F("on_hand") + res.quantity,
                updated_at=now,
            )
            inventory.refresh_from_db(fields=["on_hand", "reserved", "updated_at"])

            res.status = ReservationStatus.RELEASED
            res.released_at = now
            res.save(update_fields=["status", "released_at", "updated_at"])
            restocked += 1

            _record_movement(
                inventory=inventory,
                movement_type=MovementType.REFUND_RESTOCK,
                quantity_delta=res.quantity,
                on_hand_before=on_hand_before,
                reserved_before=reserved_before,
                reason=reason,
                actor=actor,
                reference_type="ORDER",
                reference_id=order.order_number,
            )

    return restocked


@transaction.atomic
def release_expired_reservations(product_ids: Iterable[int] | None = None) -> int:
    """
    Expire overdue ACTIVE reservations and cancel their still-PENDING orders cleanly.
    """
    from apps.orders.models import Order, OrderStatus, OrderStatusHistory

    now = timezone.now()
    qs = StockReservation.objects.filter(
        status=ReservationStatus.ACTIVE,
        expires_at__lte=now,
    )
    if product_ids is not None:
        qs = qs.filter(inventory__product_id__in=list(product_ids))

    expired_order_ids = list(qs.values_list("order_id", flat=True).distinct())
    if not expired_order_ids:
        return 0

    total_released = 0
    for order in Order.objects.select_for_update().filter(id__in=expired_order_ids):
        released = release_order_reservations(
            order=order,
            reason=f"Reservation expired for order {order.order_number}",
            actor=None,
            target_status=ReservationStatus.EXPIRED,
        )
        total_released += released
        if released > 0 and order.status == OrderStatus.PENDING:
            prev_status = order.status
            order.status = OrderStatus.CANCELLED
            order.save(update_fields=["status", "updated_at"])
            OrderStatusHistory.objects.create(
                order=order,
                from_status=prev_status,
                to_status=OrderStatus.CANCELLED,
                changed_by=None,
                reason="Stock reservation expired before payment completion.",
            )

    return total_released
