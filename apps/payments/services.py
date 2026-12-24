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
from decimal import Decimal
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
                release_order_reservations(
                    order=order,
                    reason=f"Reservation expired before payment initiation for {order.order_number}",
                    actor=None,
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
                raise PaymentProcessingError("Order reservation has expired. Please place a new order.")

            # Reuse an existing INITIATED payment if no new idempotency key requires a new attempt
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


@log_execution("payments.process_webhook")
def process_payment_webhook(
    *,
    raw_body: bytes,
    signature: str,
    payload: dict[str, Any],
) -> tuple[WebhookEvent, bool]:
    """
    Process a signed payment gateway webhook idempotently.

    Returns `(webhook_event, newly_processed)`:
    - `newly_processed=True`: first time seeing this `event_id`; state updated.
    - `newly_processed=False`: duplicate delivery; no-op with zero duplicate side effects.
    """
    if not verify_webhook_signature(raw_body, signature):
        raise InvalidWebhookSignatureError()

    event_id = str(payload.get("event_id", "")).strip()
    event_type = str(payload.get("event_type", "")).strip()
    tx_ref = str(payload.get("transaction_reference", "")).strip()
    failure_reason = str(payload.get("failure_reason", "")).strip()

    if not event_id or not event_type or not tx_ref:
        raise PaymentProcessingError(
            "Webhook payload must include 'event_id', 'event_type', and 'transaction_reference'."
        )

    if event_type not in {"payment.succeeded", "payment.failed"}:
        raise PaymentProcessingError(f"Unsupported webhook event_type '{event_type}'.")

    try:
        with transaction.atomic():
            existing_event = (
                WebhookEvent.objects.select_for_update()
                .filter(event_id=event_id)
                .first()
            )
            if existing_event is not None and existing_event.processed:
                return existing_event, False

            payment = (
                Payment.objects.select_for_update()
                .select_related("order")
                .filter(transaction_reference=tx_ref)
                .first()
            )
            if payment is None:
                raise CommerceHubError(
                    f"Payment '{tx_ref}' not found.",
                    status_code=404,
                )

            order = Order.objects.select_for_update().get(pk=payment.order_id)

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
                    payment.status = PaymentStatus.SUCCEEDED
                    payment.save(update_fields=["status", "updated_at"])

                    if order.status == OrderStatus.PENDING:
                        commit_order_reservations(order=order, actor=None)
                        order.status = OrderStatus.CONFIRMED
                        order.save(update_fields=["status", "updated_at"])
                        OrderStatusHistory.objects.create(
                            order=order,
                            from_status=OrderStatus.PENDING,
                            to_status=OrderStatus.CONFIRMED,
                            changed_by=None,
                            reason=f"Payment succeeded ({payment.transaction_reference}).",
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

    payment = Payment.objects.select_for_update().select_related("order").filter(id=payment_id).first()
    if payment is None:
        raise CommerceHubError("Payment not found.", status_code=404)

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
    order = Order.objects.select_for_update().get(pk=payment.order_id)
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
