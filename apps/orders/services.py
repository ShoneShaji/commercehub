"""
Order Checkout, State Machine, and Cancellation Services.

Key engineering guarantees:
- Atomic checkout (`transaction.atomic()`): order creation, coupon usage increment,
  inventory reservation, and cart clearing succeed together or roll back completely.
- Idempotency (`customer + idempotency_key` unique constraint + payload hash check):
  duplicate checkout requests return the original order safely without double-reserving stock.
- Immutable snapshots: product SKU/name/price and billing/shipping addresses are frozen at checkout.
- Strict state machine: shipped/delivered orders cannot be cancelled via ordinary cancellation.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import timezone

from apps.accounts.models import Address, User
from apps.cart.models import Cart, CartItem, Coupon
from apps.cart.services import compute_pricing, get_or_create_cart
from apps.common.exceptions import (
    CommerceHubError,
    CouponValidationError,
    EmptyCartError,
    IdempotencyConflictError,
    InvalidStateTransitionError,
    ProductUnavailableError,
)
from apps.common.utils import canonical_payload_hash, log_execution, quantize_money
from apps.inventory.services import (
    release_order_reservations,
    reserve_stock_for_order,
    restock_committed_order,
)
from apps.orders.models import Order, OrderItem, OrderStatus, OrderStatusHistory

ALLOWED_ADMIN_TRANSITIONS: dict[str, set[str]] = {
    OrderStatus.PENDING: {
        OrderStatus.CONFIRMED,
        OrderStatus.CANCELLED,
        OrderStatus.PAYMENT_FAILED,
    },
    OrderStatus.CONFIRMED: {
        OrderStatus.PROCESSING,
        OrderStatus.CANCELLED,
        OrderStatus.REFUNDED,
    },
    OrderStatus.PROCESSING: {
        OrderStatus.SHIPPED,
        OrderStatus.CANCELLED,
        OrderStatus.REFUNDED,
    },
    OrderStatus.SHIPPED: {
        OrderStatus.DELIVERED,
    },
    OrderStatus.DELIVERED: {
        OrderStatus.REFUNDED,
    },
    OrderStatus.CANCELLED: set(),
    OrderStatus.PAYMENT_FAILED: set(),
    OrderStatus.REFUNDED: set(),
}

CUSTOMER_CANCELLABLE_STATUSES: set[str] = {
    OrderStatus.PENDING,
    OrderStatus.CONFIRMED,
}

ADMIN_CANCELLABLE_STATUSES: set[str] = {
    OrderStatus.PENDING,
    OrderStatus.CONFIRMED,
    OrderStatus.PROCESSING,
}

REQUIRED_ADDRESS_FIELDS = ("recipient_name", "line1", "city", "state", "postal_code", "country")


def _resolve_address_snapshot(
    *,
    user: User,
    address_id: int | None,
    address_data: dict[str, Any] | None,
    field_label: str,
) -> dict[str, str]:
    if address_id is not None:
        address = Address.objects.filter(id=address_id, user=user).first()
        if address is None:
            raise CommerceHubError(f"Invalid {field_label} address ID.", status_code=400)
        return address.to_snapshot()

    if address_data:
        missing = [f for f in REQUIRED_ADDRESS_FIELDS if not str(address_data.get(f, "")).strip()]
        if missing:
            raise CommerceHubError(
                f"Missing required {field_label} address fields: {', '.join(missing)}.",
                details={"missing_fields": missing},
            )
        return {
            "label": str(address_data.get("label", field_label.title())).strip(),
            "recipient_name": str(address_data["recipient_name"]).strip(),
            "phone": str(address_data.get("phone", "")).strip(),
            "line1": str(address_data["line1"]).strip(),
            "line2": str(address_data.get("line2", "")).strip(),
            "city": str(address_data["city"]).strip(),
            "state": str(address_data["state"]).strip(),
            "postal_code": str(address_data["postal_code"]).strip(),
            "country": str(address_data.get("country", "US")).strip(),
        }

    default_addr = Address.objects.filter(user=user).order_by("-is_default", "-updated_at").first()
    if default_addr is not None:
        return default_addr.to_snapshot()

    raise CommerceHubError(
        f"A {field_label} address is required to complete checkout.",
        status_code=400,
    )


def _check_existing_idempotent_order(
    *,
    user: User,
    idempotency_key: str,
    payload_hash: str,
) -> Order | None:
    existing = (
        Order.objects.select_for_update()
        .prefetch_related("items", "status_history")
        .filter(customer=user, idempotency_key=idempotency_key)
        .first()
    )
    if existing is None:
        return None
    if existing.idempotency_payload_hash and existing.idempotency_payload_hash != payload_hash:
        raise IdempotencyConflictError()
    return existing


@log_execution("orders.checkout_cart")
def checkout_cart(
    *,
    user: User,
    shipping_address_id: int | None = None,
    shipping_address: dict[str, Any] | None = None,
    billing_address_id: int | None = None,
    billing_address: dict[str, Any] | None = None,
    coupon_code: str | None = None,
    notes: str = "",
    idempotency_key: str | None = None,
) -> tuple[Order, bool]:
    """
    Convert the user's cart into an Order atomically, reserving stock and freezing snapshots.
    Returns `(order, created)` where `created=False` indicates an idempotent replay.
    """
    clean_key = (idempotency_key or "").strip() or None
    shipping_snapshot = _resolve_address_snapshot(
        user=user,
        address_id=shipping_address_id,
        address_data=shipping_address,
        field_label="shipping",
    )
    if billing_address_id is not None or billing_address is not None:
        billing_snapshot = _resolve_address_snapshot(
            user=user,
            address_id=billing_address_id,
            address_data=billing_address,
            field_label="billing",
        )
    else:
        billing_snapshot = dict(shipping_snapshot)

    normalized_coupon_code = (coupon_code or "").strip().upper()
    payload_hash = canonical_payload_hash(
        {
            "shipping": shipping_snapshot,
            "billing": billing_snapshot,
            "coupon_code": normalized_coupon_code,
            "notes": notes.strip(),
        }
    )

    try:
        with transaction.atomic():
            if clean_key:
                existing = _check_existing_idempotent_order(
                    user=user,
                    idempotency_key=clean_key,
                    payload_hash=payload_hash,
                )
                if existing is not None:
                    return existing, False

            cart = get_or_create_cart(user)
            cart = Cart.objects.select_for_update(of=("self",)).select_related("coupon").get(pk=cart.pk)

            cart_items = list(
                CartItem.objects.filter(cart=cart)
                .select_related("product", "product__category")
                .order_by("product_id")
            )
            if not cart_items:
                raise EmptyCartError()

            # Revalidate every product & category status inside the transaction
            unavailable = [
                {"product_id": ci.product_id, "sku": ci.product.sku, "name": ci.product.name}
                for ci in cart_items
                if not ci.product.is_active or not ci.product.category.is_active
            ]
            if unavailable:
                raise ProductUnavailableError(
                    f"Product '{unavailable[0]['name']}' is no longer available.",
                    details={"unavailable_items": unavailable},
                )

            subtotal = quantize_money(
                sum((ci.product.price * ci.quantity for ci in cart_items), Decimal("0.00"))
            )

            # Resolve & lock coupon if provided or stored on cart
            coupon: Coupon | None = None
            target_code = normalized_coupon_code or (cart.coupon.code if cart.coupon else "")
            if target_code:
                coupon = Coupon.objects.select_for_update().filter(code=target_code).first()
                if coupon is None:
                    raise CouponValidationError(f"Coupon '{target_code}' does not exist.")
                coupon.validate_for_subtotal(subtotal)

                # Conditional atomic increment guarantees coupon usage_limit is never exceeded
                updated = Coupon.objects.filter(pk=coupon.pk).filter(
                    Q(usage_limit__isnull=True) | Q(times_used__lt=F("usage_limit"))
                ).update(times_used=F("times_used") + 1, updated_at=timezone.now())
                if updated != 1:
                    raise CouponValidationError("This coupon has reached its maximum usage limit.")

            discount, tax, shipping, total, _ = compute_pricing(
                subtotal=subtotal,
                coupon=coupon,
                strict_coupon=True,
            )

            ttl_minutes = settings.COMMERCE_RESERVATION_TTL_MINUTES
            expires_at = timezone.now() + timedelta(minutes=ttl_minutes)

            order = Order.objects.create(
                customer=user,
                status=OrderStatus.PENDING,
                subtotal=subtotal,
                discount_amount=discount,
                tax_amount=tax,
                shipping_amount=shipping,
                total_amount=total,
                coupon=coupon,
                coupon_code=coupon.code if coupon else "",
                shipping_address_snapshot=shipping_snapshot,
                billing_address_snapshot=billing_snapshot,
                notes=notes.strip(),
                idempotency_key=clean_key,
                idempotency_payload_hash=payload_hash if clean_key else "",
                reservation_expires_at=expires_at,
            )

            order_items = [
                OrderItem(
                    order=order,
                    product=ci.product,
                    product_sku=ci.product.sku,
                    product_name=ci.product.name,
                    category_name=ci.product.category.name,
                    unit_price=ci.product.price,
                    quantity=ci.quantity,
                    line_total=quantize_money(ci.product.price * ci.quantity),
                )
                for ci in cart_items
            ]
            OrderItem.objects.bulk_create(order_items)

            OrderStatusHistory.objects.create(
                order=order,
                from_status="",
                to_status=OrderStatus.PENDING,
                changed_by=user,
                reason="Order placed via checkout; stock reserved pending payment.",
            )

            reserve_stock_for_order(
                order=order,
                items=[(ci.product_id, ci.quantity) for ci in cart_items],
                actor=user,
                ttl_minutes=ttl_minutes,
            )

            # Clear cart inside the same transaction
            CartItem.objects.filter(cart=cart).delete()
            if cart.coupon_id is not None:
                cart.coupon = None
                cart.save(update_fields=["coupon", "updated_at"])

            return order, True
    except IntegrityError:
        # Handle concurrent duplicate checkout racing past initial idempotency lookup
        if clean_key:
            existing = Order.objects.filter(customer=user, idempotency_key=clean_key).first()
            if existing is not None:
                if existing.idempotency_payload_hash and existing.idempotency_payload_hash != payload_hash:
                    raise IdempotencyConflictError()
                return existing, False
        raise


@log_execution("orders.cancel_order")
@transaction.atomic
def cancel_order(
    *,
    order_id: int,
    actor: User,
    reason: str = "Cancelled by customer",
) -> Order:
    """
    Cancel an eligible order and release/restock inventory EXACTLY ONCE.

    - Customers can cancel only their own PENDING or CONFIRMED orders.
    - Admins can cancel PENDING, CONFIRMED, or PROCESSING orders.
    - Shipped or delivered orders CANNOT be cancelled through this flow.
    """
    order = Order.objects.select_for_update().filter(id=order_id).first()
    if order is None:
        raise CommerceHubError("Order not found.", status_code=404)

    if not actor.is_admin_role and order.customer_id != actor.id:
        raise CommerceHubError("You do not have permission to cancel this order.", status_code=403)

    # Idempotent no-op if already cancelled: stock was already released once.
    if order.status == OrderStatus.CANCELLED:
        return order

    allowed_statuses = ADMIN_CANCELLABLE_STATUSES if actor.is_admin_role else CUSTOMER_CANCELLABLE_STATUSES
    if order.status not in allowed_statuses:
        raise InvalidStateTransitionError(
            f"Orders in '{order.status}' status cannot be cancelled.",
            details={"current_status": order.status, "requested_status": OrderStatus.CANCELLED},
        )

    previous_status = order.status
    cancel_reason = reason.strip() or ("Cancelled by admin" if actor.is_admin_role else "Cancelled by customer")
    refund_refs: list[str] = []

    # Release ACTIVE holds (if PENDING) or restock COMMITTED items + refund paid payments (if CONFIRMED/PROCESSING)
    if previous_status == OrderStatus.PENDING:
        release_order_reservations(
            order=order,
            reason=f"Order {order.order_number} cancelled: {cancel_reason}",
            actor=actor,
        )
    else:
        from apps.payments.services import refund_order_payments

        restock_committed_order(
            order=order,
            reason=f"Paid order {order.order_number} cancelled before dispatch: {cancel_reason}",
            actor=actor,
        )
        refunds = refund_order_payments(
            order=order,
            reason=f"Automatic refund on cancellation of order {order.order_number}: {cancel_reason}",
            actor=actor,
        )
        refund_refs = [r.refund_reference for r in refunds]

    order.status = OrderStatus.CANCELLED
    order.save(update_fields=["status", "updated_at"])

    history_reason = cancel_reason
    if refund_refs:
        history_reason = f"{cancel_reason} (Automatic refund issued: {', '.join(refund_refs)})"

    OrderStatusHistory.objects.create(
        order=order,
        from_status=previous_status,
        to_status=OrderStatus.CANCELLED,
        changed_by=actor,
        reason=history_reason,
    )
    return order


@log_execution("orders.transition_status")
@transaction.atomic
def transition_order_status(
    *,
    order_id: int,
    new_status: str,
    actor: User,
    reason: str = "",
) -> Order:
    """Admin-only validated state transition with full audit history."""
    if not actor.is_admin_role:
        raise CommerceHubError("Only administrators can transition order statuses.", status_code=403)

    if new_status not in OrderStatus.values:
        raise CommerceHubError(f"Unknown order status '{new_status}'.", status_code=400)

    order = Order.objects.select_for_update().filter(id=order_id).first()
    if order is None:
        raise CommerceHubError("Order not found.", status_code=404)

    if order.status == new_status:
        return order

    if new_status == OrderStatus.CANCELLED:
        return cancel_order(order_id=order.id, actor=actor, reason=reason or "Cancelled by admin")

    allowed = ALLOWED_ADMIN_TRANSITIONS.get(order.status, set())
    if new_status not in allowed:
        raise InvalidStateTransitionError(
            f"Cannot transition order from '{order.status}' to '{new_status}'.",
            details={
                "current_status": order.status,
                "requested_status": new_status,
                "allowed_transitions": sorted(allowed),
            },
        )

    previous_status = order.status
    if new_status == OrderStatus.PAYMENT_FAILED and previous_status == OrderStatus.PENDING:
        release_order_reservations(
            order=order,
            reason=reason or f"Order {order.order_number} marked payment failed",
            actor=actor,
        )

    order.status = new_status
    order.save(update_fields=["status", "updated_at"])

    OrderStatusHistory.objects.create(
        order=order,
        from_status=previous_status,
        to_status=new_status,
        changed_by=actor,
        reason=reason.strip() or f"Status updated to {new_status} by {actor.email}",
    )
    return order
