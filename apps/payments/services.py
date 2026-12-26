"""
Simulated Payment Gateway, HMAC-SHA256 Webhook Handler, and Refund Services.

Reliability Guarantees:
- Payment initiation is idempotent per (order, idempotency_key) and always uses
  the server-side `order.total_amount`.
- Webhook callbacks verify HMAC-SHA256 signatures and deduplicate by unique `event_id`
  under `transaction.atomic()` + row locks. Repeated deliveries of the same event
  return safely with zero duplicate payment, order, or inventory side effects.
- Payment/Refund states are tracked independently of Order fulfillment states.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from decimal import Decimal, InvalidOperation
from typing import Any

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from apps.accounts.models import User
from apps.common.exceptions import (
    CommerceHubError,
    InvalidStateTransitionError,
    InvalidWebhookSignatureError,
    PaymentProcessingError,
)
from apps.common.utils import log_execution, quantize_money
from apps.inventory.models import ReservationStatus, StockReservation
from apps.inventory.services import commit_order_reservations, release_order_reservations
from apps.orders.models import Order, OrderStatus, OrderStatusHistory
from apps.payments.models import Payment, PaymentStatus, Refund, RefundStatus, WebhookEvent


def compute_webhook_signature(raw_body: bytes) -> str:
    """Compute hex HMAC-SHA256 signature for simulated webhook payloads."""
    secret = settings.PAYMENT_WEBHOOK_SECRET.encode("utf-8")
    return hmac.new(secret, raw_body, hashlib.sha256).hexdigest()


def verify_webhook_signature(raw_body: bytes, provided_signature: str) -> bool:
    """Constant-time HMAC-SHA256 signature verification."""
    if not provided_signature:
        return False
    expected = compute_webhook_signature(raw_body)
    return hmac.compare_digest(expected, provided_signature.strip())


@log_execution("payments.initiate_payment")
def initiate_payment(
    *,
    order_id: int,
    user: User,
    idempotency_key: str | None = None,
    payment_method: str = "SIMULATED_CARD",
) -> tuple[Payment, bool]:
    """
    Initiate a simulated payment for a PENDING order.
    Returns `(payment, created)` where `created=False` denotes an idempotent replay.
    """
    clean_key = (idempotency_key or "").strip() or None
    reservation_expired = False

    try:
        with transaction.atomic():
            order = Order.objects.select_for_update().filter(id=order_id).first()
            if order is None:
                raise CommerceHubError("Order not found.", status_code=404)

            if not user.is_admin_role and order.customer_id != user.id:
                raise CommerceHubError("You do not have permission to pay for this order.", status_code=403)

            if clean_key:
                existing = Payment.objects.filter(order=order, idempotency_key=clean_key).first()
                if existing is not None:
                    return existing, False

            if order.status != OrderStatus.PENDING:
                raise InvalidStateTransitionError(
                    f"Cannot initiate payment for an order in '{order.status}' status.",
                    details={"order_status": order.status},
                )

            if order.reservation_expires_at and order.reservation_expires_at <= timezone.now():
                # Release stock and cancel the expired order inside the atomic block,
                # then exit cleanly so these changes COMMIT before raising the error.
                release_order_reservations(
                    order=order,
                    reason=f"Reservation expired before payment initiation for {order.order_number}",
                    actor=None,
                    target_status=ReservationStatus.EXPIRED,
                )
                order.status = OrderStatus.CANCELLED
                order.save(update_fields=["status", "updated_at"])
                OrderStatusHistory.objects.create(
                    order=order,
                    from_status=OrderStatus.PENDING,
                    to_status=OrderStatus.CANCELLED,
                    changed_by=None,
                    reason="Reservation expired before payment initiation.",
                )
                reservation_expired = True
            else:
                payment = Payment.objects.create(
                    order=order,
                    idempotency_key=clean_key,
                    amount=order.total_amount,
                    currency="USD",
                    status=PaymentStatus.INITIATED,
                    provider="SIMULATED",
                    metadata={"payment_method": payment_method},
                )
                return payment, True
    except IntegrityError:
        if clean_key:
            existing = Payment.objects.filter(order_id=order_id, idempotency_key=clean_key).first()
            if existing is not None:
                return existing, False
        raise

    if reservation_expired:
        raise PaymentProcessingError("Order reservation has expired. Please place a new order.")

    raise PaymentProcessingError("Unable to initiate payment.")


def _compensate_late_payment(
    *,
    payment: Payment,
    order: Order,
    reason: str,
    compensation_code: str,
) -> Refund:
    """
    Automatically issue a full compensation refund when a `payment.succeeded` webhook
    arrives after reservation expiry, order cancellation, or for an already-settled order.
    Must be called inside an active transaction where both `order` and `payment` are locked.
    """
    refund = Refund.objects.create(
        payment=payment,
        order=order,
        amount=payment.amount,
        status=RefundStatus.SUCCEEDED,
        reason=reason,
        initiated_by=None,
    )
    metadata = dict(payment.metadata or {})
    metadata.update(
        {
            "late_payment_compensated": True,
            "compensation_reason": compensation_code,
            "compensation_refund_reference": refund.refund_reference,
        }
    )
    payment.status = PaymentStatus.REFUNDED
    payment.metadata = metadata
    payment.save(update_fields=["status", "metadata", "updated_at"])

    OrderStatusHistory.objects.create(
        order=order,
        from_status=order.status,
        to_status=order.status,
        changed_by=None,
        reason=(
            f"Late payment {payment.transaction_reference} automatically refunded "
            f"({refund.refund_reference}): {reason}"
        ),
    )
    return refund


def refund_order_payments(
    *,
    order: Order,
    reason: str,
    actor: User | None = None,
) -> list[Refund]:
    """
    Automatically refund the remaining unrefunded balance of all SUCCEEDED or
    PARTIALLY_REFUNDED payments on an order (used when cancelling a paid order).

    Idempotent: payments already fully refunded are skipped without creating duplicate refunds.
    Must be invoked inside an active transaction where `order` is locked (`Order -> Payment` lock order).
    """
    refundable_payments = list(
        Payment.objects.select_for_update()
        .filter(
            order=order,
            status__in=[PaymentStatus.SUCCEEDED, PaymentStatus.PARTIALLY_REFUNDED],
        )
        .order_by("id")
    )
    refunds: list[Refund] = []
    for payment in refundable_payments:
        already_refunded = (
            payment.refunds.filter(status=RefundStatus.SUCCEEDED).aggregate(total=Sum("amount"))["total"]
            or Decimal("0.00")
        )
        remaining = quantize_money(payment.amount - already_refunded)
        if remaining <= Decimal("0.00"):
            if payment.status != PaymentStatus.REFUNDED:
                payment.status = PaymentStatus.REFUNDED
                payment.save(update_fields=["status", "updated_at"])
            continue

        refund = Refund.objects.create(
            payment=payment,
            order=order,
            amount=remaining,
            status=RefundStatus.SUCCEEDED,
            reason=reason,
            initiated_by=actor,
        )
        payment.status = PaymentStatus.REFUNDED
        payment.save(update_fields=["status", "updated_at"])
        refunds.append(refund)
    return refunds


def _validate_webhook_payload(payload: Any) -> tuple[str, str, str, Decimal, str, str]:
    """
    Validate webhook payload schema and parse monetary fields strictly.

    Returns `(event_id, event_type, tx_ref, amount, currency, failure_reason)`.
    Raises `PaymentProcessingError` on missing, non-object, or malformed values.
    """
    if not isinstance(payload, dict):
        raise PaymentProcessingError("Webhook payload must be a JSON object.")

    event_id = str(payload.get("event_id") or "").strip()
    event_type = str(payload.get("event_type") or "").strip()
    tx_ref = str(payload.get("transaction_reference") or "").strip()
    failure_reason = str(payload.get("failure_reason") or "").strip()

    if not event_id or not event_type or not tx_ref:
        raise PaymentProcessingError(
            "Webhook payload must include 'event_id', 'event_type', and 'transaction_reference'."
        )

    if event_type not in {"payment.succeeded", "payment.failed"}:
        raise PaymentProcessingError(f"Unsupported webhook event_type '{event_type}'.")

    if "amount" not in payload or payload["amount"] is None or isinstance(payload["amount"], bool):
        raise PaymentProcessingError("Webhook payload must include a valid 'amount'.")

    raw_amount = str(payload["amount"]).strip()
    if not raw_amount:
        raise PaymentProcessingError("Webhook payload must include a valid 'amount'.")

    try:
        parsed_amount = Decimal(raw_amount)
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise PaymentProcessingError("Malformed webhook 'amount' value.") from exc

    if not parsed_amount.is_finite() or parsed_amount < Decimal("0.00"):
        raise PaymentProcessingError("Webhook 'amount' must be a finite non-negative number.")

    if parsed_amount != quantize_money(parsed_amount):
        raise PaymentProcessingError("Webhook 'amount' cannot have more than 2 decimal places.")

    raw_currency = payload.get("currency")
    if not isinstance(raw_currency, str) or not raw_currency.strip():
        raise PaymentProcessingError("Webhook payload must include a valid 'currency'.")

    currency = raw_currency.strip().upper()
    if len(currency) != 3 or not currency.isalpha():
        raise PaymentProcessingError("Malformed webhook 'currency' code.")

    return event_id, event_type, tx_ref, quantize_money(parsed_amount), currency, failure_reason


@log_execution("payments.process_webhook")
def process_payment_webhook(
    *,
    raw_body: bytes,
    signature: str,
    payload: dict[str, Any],
) -> tuple[WebhookEvent, bool]:
    """
    Process a signed payment gateway webhook idempotently.

    Consistency guarantees:
    - Validates HMAC-SHA256 signature, strict payload schema, and exact `amount` + `currency`
      match against the stored `Payment` before mutating any state.
    - Canonical lock order (`Order` before `Payment`) prevents deadlocks with `cancel_order()`.
    - On `payment.succeeded`:
      * If the order is `PENDING` with an active, unexpired stock reservation: commits inventory,
        marks payment `SUCCEEDED`, and transitions the order to `CONFIRMED`.
      * If the reservation has expired while the order is still `PENDING`: releases any lingering
        expired holds, cancels the order, and issues an automatic full compensation refund.
      * If the order is already `CANCELLED`, `PAYMENT_FAILED`, `REFUNDED`, or already settled:
        does NOT confirm the order or mutate inventory, and issues an automatic full compensation
        refund so payment, refund, order, and inventory states remain consistent.

    Returns `(webhook_event, newly_processed)`:
    - `newly_processed=True`: first time seeing this `event_id`; state updated.
    - `newly_processed=False`: duplicate delivery; no-op with zero duplicate side effects.
    """
    if not verify_webhook_signature(raw_body, signature):
        raise InvalidWebhookSignatureError()

    event_id, event_type, tx_ref, webhook_amount, webhook_currency, failure_reason = (
        _validate_webhook_payload(payload)
    )

    try:
        with transaction.atomic():
            existing_event = (
                WebhookEvent.objects.select_for_update()
                .filter(event_id=event_id)
                .first()
            )
            if existing_event is not None and existing_event.processed:
                return existing_event, False

            payment_order_id = (
                Payment.objects.filter(transaction_reference=tx_ref)
                .values_list("order_id", flat=True)
                .first()
            )
            if payment_order_id is None:
                raise CommerceHubError(
                    f"Payment '{tx_ref}' not found.",
                    status_code=404,
                )

            # Canonical lock order: Order first, then Payment (matches cancel_order).
            order = Order.objects.select_for_update().get(pk=payment_order_id)
            payment = Payment.objects.select_for_update().get(transaction_reference=tx_ref)

            # Verify webhook amount and currency against stored Payment before any state change.
            if webhook_amount != payment.amount:
                raise PaymentProcessingError(
                    "Payment amount mismatch.",
                    details={"expected": str(payment.amount), "received": str(webhook_amount)},
                )
            if webhook_currency != payment.currency.upper():
                raise PaymentProcessingError(
                    "Currency mismatch.",
                    details={"expected": payment.currency.upper(), "received": webhook_currency},
                )

            webhook_event = existing_event or WebhookEvent.objects.create(
                event_id=event_id,
                event_type=event_type,
                payment=payment,
                payload=payload,
                signature_verified=True,
                processed=False,
            )

            if event_type == "payment.succeeded":
                if payment.status in {PaymentStatus.INITIATED, PaymentStatus.PENDING}:
                    now = timezone.now()
                    if order.status == OrderStatus.PENDING:
                        reservation_expired = bool(
                            order.reservation_expires_at and order.reservation_expires_at <= now
                        )
                        has_active_reservation = StockReservation.objects.filter(
                            order=order,
                            status=ReservationStatus.ACTIVE,
                            expires_at__gt=now,
                        ).exists()

                        if not reservation_expired and has_active_reservation:
                            commit_order_reservations(order=order, actor=None)
                            payment.status = PaymentStatus.SUCCEEDED
                            payment.save(update_fields=["status", "updated_at"])

                            order.status = OrderStatus.CONFIRMED
                            order.save(update_fields=["status", "updated_at"])
                            OrderStatusHistory.objects.create(
                                order=order,
                                from_status=OrderStatus.PENDING,
                                to_status=OrderStatus.CONFIRMED,
                                changed_by=None,
                                reason=f"Payment succeeded ({payment.transaction_reference}).",
                            )
                        else:
                            # Reservation expired before payment succeeded: release expired holds,
                            # cancel the order, and automatically refund the late payment.
                            release_order_reservations(
                                order=order,
                                reason=f"Reservation expired before late payment {payment.transaction_reference}",
                                actor=None,
                                target_status=ReservationStatus.EXPIRED,
                            )
                            order.status = OrderStatus.CANCELLED
                            order.save(update_fields=["status", "updated_at"])
                            OrderStatusHistory.objects.create(
                                order=order,
                                from_status=OrderStatus.PENDING,
                                to_status=OrderStatus.CANCELLED,
                                changed_by=None,
                                reason="Reservation expired before payment completion.",
                            )
                            _compensate_late_payment(
                                payment=payment,
                                order=order,
                                reason=(
                                    f"Payment {payment.transaction_reference} succeeded after "
                                    f"reservation expired for order {order.order_number}."
                                ),
                                compensation_code="reservation_expired",
                            )
                    else:
                        # Order was already cancelled, failed, refunded, or confirmed by another payment.
                        # Never confirm or deduct inventory; automatically refund the late/duplicate capture.
                        _compensate_late_payment(
                            payment=payment,
                            order=order,
                            reason=(
                                f"Late payment {payment.transaction_reference} succeeded while "
                                f"order {order.order_number} was already '{order.status}'."
                            ),
                            compensation_code=f"order_already_{order.status.lower()}",
                        )

            elif event_type == "payment.failed":
                if payment.status in {PaymentStatus.INITIATED, PaymentStatus.PENDING}:
                    payment.status = PaymentStatus.FAILED
                    payment.failure_reason = failure_reason or "Payment declined by simulated gateway."
                    payment.save(update_fields=["status", "failure_reason", "updated_at"])

                    if order.status == OrderStatus.PENDING:
                        release_order_reservations(
                            order=order,
                            reason=f"Payment failed ({payment.transaction_reference}): {payment.failure_reason}",
                            actor=None,
                        )
                        order.status = OrderStatus.PAYMENT_FAILED
                        order.save(update_fields=["status", "updated_at"])
                        OrderStatusHistory.objects.create(
                            order=order,
                            from_status=OrderStatus.PENDING,
                            to_status=OrderStatus.PAYMENT_FAILED,
                            changed_by=None,
                            reason=f"Payment failed: {payment.failure_reason}",
                        )

            webhook_event.payment = payment
            webhook_event.signature_verified = True
            webhook_event.processed = True
            webhook_event.processed_at = timezone.now()
            webhook_event.save(
                update_fields=["payment", "signature_verified", "processed", "processed_at"]
            )
            return webhook_event, True
    except IntegrityError:
        # Concurrent delivery of the exact same event_id hit unique constraint
        existing_event = WebhookEvent.objects.filter(event_id=event_id).first()
        if existing_event is not None:
            return existing_event, False
        raise


def simulate_gateway_callback(
    *,
    payment: Payment,
    outcome: str,
    event_id: str | None = None,
    failure_reason: str = "",
) -> tuple[WebhookEvent, bool]:
    """
    Helper for the simulated gateway UI / test flows: builds a signed JSON webhook
    event and dispatches it through the exact same `process_payment_webhook` pipeline.
    """
    if outcome not in {"success", "failure"}:
        raise PaymentProcessingError("Simulated outcome must be 'success' or 'failure'.")

    payload: dict[str, Any] = {
        "event_id": event_id or f"evt_{uuid.uuid4().hex[:16]}",
        "event_type": "payment.succeeded" if outcome == "success" else "payment.failed",
        "transaction_reference": payment.transaction_reference,
        "amount": str(payment.amount),
        "currency": payment.currency,
    }
    if outcome == "failure":
        payload["failure_reason"] = failure_reason or "Simulated card decline (insufficient funds)."

    raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    signature = compute_webhook_signature(raw_body)
    return process_payment_webhook(raw_body=raw_body, signature=signature, payload=payload)


@log_execution("payments.create_refund")
@transaction.atomic
def create_refund(
    *,
    payment_id: int,
    amount: Decimal | None,
    reason: str,
    actor: User,
) -> Refund:
    """
    Create a full or partial refund for a succeeded payment (Admin only).
    Tracks refund state independently and transitions Order to REFUNDED on full refund.
    """
    if not actor.is_admin_role:
        raise CommerceHubError("Only administrators can issue refunds.", status_code=403)

    if not reason or not reason.strip():
        raise CommerceHubError("A reason is required to issue a refund.")

    payment_order_id = (
        Payment.objects.filter(id=payment_id).values_list("order_id", flat=True).first()
    )
    if payment_order_id is None:
        raise CommerceHubError("Payment not found.", status_code=404)

    # Canonical lock order: Order first, then Payment.
    order = Order.objects.select_for_update().get(pk=payment_order_id)
    payment = Payment.objects.select_for_update().get(id=payment_id)

    if payment.status not in {PaymentStatus.SUCCEEDED, PaymentStatus.PARTIALLY_REFUNDED}:
        raise InvalidStateTransitionError(
            f"Payments in '{payment.status}' status cannot be refunded."
        )

    already_refunded = (
        payment.refunds.filter(status=RefundStatus.SUCCEEDED).aggregate(total=Sum("amount"))["total"]
        or Decimal("0.00")
    )
    remaining_refundable = quantize_money(payment.amount - already_refunded)
    refund_amount = quantize_money(amount) if amount is not None else remaining_refundable

    if refund_amount <= Decimal("0.00"):
        raise PaymentProcessingError("Refund amount must be greater than 0.")
    if refund_amount > remaining_refundable:
        raise PaymentProcessingError(
            f"Refund amount (${refund_amount:.2f}) exceeds remaining refundable balance (${remaining_refundable:.2f})."
        )

    refund = Refund.objects.create(
        payment=payment,
        order=payment.order,
        amount=refund_amount,
        status=RefundStatus.SUCCEEDED,
        reason=reason.strip(),
        initiated_by=actor,
    )

    new_total_refunded = quantize_money(already_refunded + refund_amount)
    if new_total_refunded >= payment.amount:
        payment.status = PaymentStatus.REFUNDED
    else:
        payment.status = PaymentStatus.PARTIALLY_REFUNDED
    payment.save(update_fields=["status", "updated_at"])

    # Update order status on full refund if order isn't already REFUNDED/CANCELLED
    if payment.status == PaymentStatus.REFUNDED and order.status not in {
        OrderStatus.REFUNDED,
        OrderStatus.CANCELLED,
    }:
        prev = order.status
        order.status = OrderStatus.REFUNDED
        order.save(update_fields=["status", "updated_at"])
        OrderStatusHistory.objects.create(
            order=order,
            from_status=prev,
            to_status=OrderStatus.REFUNDED,
            changed_by=actor,
            reason=f"Full refund issued ({refund.refund_reference}): {reason.strip()}",
        )

    return refund
