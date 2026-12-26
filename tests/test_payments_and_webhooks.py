"""Tests for simulated payment initiation, HMAC webhook verification, idempotency, and refunds."""

from __future__ import annotations

from datetime import timedelta
import json
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.inventory.models import Inventory, InventoryMovement, MovementType, ReservationStatus, StockReservation
from apps.inventory.services import release_expired_reservations
from apps.orders.models import Order, OrderStatus
from apps.payments.models import Payment, PaymentStatus, Refund, RefundStatus
from apps.payments.services import compute_webhook_signature


@pytest.mark.django_db
class TestPaymentsAndWebhooks:
    def _create_order_and_payment(self, client, product, addr, key_prefix="p"):
        client.post("/api/cart/items/", {"product_id": product.id, "quantity": 2}, format="json")
        order_resp = client.post(
            "/api/checkout/",
            {"shipping_address_id": addr.id},
            HTTP_IDEMPOTENCY_KEY=f"{key_prefix}-checkout",
            format="json",
        )
        assert order_resp.status_code == 201
        order_id = order_resp.data["id"]

        pay_resp = client.post(
            "/api/payments/initiate/",
            {"order_id": order_id},
            HTTP_IDEMPOTENCY_KEY=f"{key_prefix}-pay",
            format="json",
        )
        assert pay_resp.status_code == 201
        return order_resp.data, pay_resp.data

    def test_payment_initiation_idempotency(self, auth_client, customer_user, make_product, make_address):
        product = make_product(price=Decimal("50.00"), stock=5)
        addr = make_address(customer_user)
        client = auth_client(customer_user)
        order, p1 = self._create_order_and_payment(client, product, addr, key_prefix="idem")

        p2 = client.post(
            "/api/payments/initiate/",
            {"order_id": order["id"]},
            HTTP_IDEMPOTENCY_KEY="idem-pay",
            format="json",
        )
        assert p2.status_code == 200
        assert p2["X-Idempotent-Replay"] == "true"
        assert p2.data["transaction_reference"] == p1["transaction_reference"]
        assert Payment.objects.filter(order_id=order["id"]).count() == 1

    def test_webhook_rejects_invalid_signature(self, api_client, auth_client, customer_user, make_product, make_address):
        product = make_product(price=Decimal("50.00"), stock=5)
        addr = make_address(customer_user)
        _, payment = self._create_order_and_payment(auth_client(customer_user), product, addr, key_prefix="sig")

        body = json.dumps(
            {
                "event_id": "evt_bad_sig",
                "event_type": "payment.succeeded",
                "transaction_reference": payment["transaction_reference"],
                "amount": payment["amount"],
                "currency": payment["currency"],
            }
        ).encode("utf-8")
        resp = api_client.post(
            "/api/payments/webhook/",
            data=body,
            content_type="application/json",
            HTTP_X_COMMERCEHUB_SIGNATURE="tampered-signature",
        )
        assert resp.status_code == 401
        assert resp.data["error"]["code"] == "invalid_webhook_signature"

    def test_repeated_success_webhook_causes_no_duplicate_effects(
        self, api_client, auth_client, customer_user, make_product, make_address
    ):
        product = make_product(price=Decimal("50.00"), stock=10)
        addr = make_address(customer_user)
        order, payment = self._create_order_and_payment(auth_client(customer_user), product, addr, key_prefix="ok")

        body = json.dumps(
            {
                "event_id": "evt_unique_success_1",
                "event_type": "payment.succeeded",
                "transaction_reference": payment["transaction_reference"],
                "amount": payment["amount"],
                "currency": payment["currency"],
            }
        ).encode("utf-8")
        sig = compute_webhook_signature(body)

        first = api_client.post(
            "/api/payments/webhook/",
            data=body,
            content_type="application/json",
            HTTP_X_COMMERCEHUB_SIGNATURE=sig,
        )
        assert first.status_code == 200
        assert first.data["newly_processed"] is True

        inv = Inventory.objects.get(product=product)
        assert inv.on_hand == 8  # 10 - 2 committed
        assert inv.reserved == 0
        assert Order.objects.get(id=order["id"]).status == OrderStatus.CONFIRMED

        # Deliver the EXACT SAME webhook event a second time
        second = api_client.post(
            "/api/payments/webhook/",
            data=body,
            content_type="application/json",
            HTTP_X_COMMERCEHUB_SIGNATURE=sig,
        )
        assert second.status_code == 200
        assert second.data["already_processed"] is True
        assert second.data["newly_processed"] is False

        # Inventory MUST still be 8 (no double deduction) and history count unchanged
        inv.refresh_from_db()
        assert inv.on_hand == 8
        assert inv.reserved == 0
        assert Order.objects.get(id=order["id"]).status_history.count() == 2

    def test_payment_failure_webhook_releases_stock_once(
        self, api_client, auth_client, customer_user, make_product, make_address
    ):
        product = make_product(price=Decimal("40.00"), stock=5)
        addr = make_address(customer_user)
        order, payment = self._create_order_and_payment(auth_client(customer_user), product, addr, key_prefix="fail")

        body = json.dumps(
            {
                "event_id": "evt_unique_fail_1",
                "event_type": "payment.failed",
                "transaction_reference": payment["transaction_reference"],
                "amount": payment["amount"],
                "currency": payment["currency"],
                "failure_reason": "Card declined",
            }
        ).encode("utf-8")
        sig = compute_webhook_signature(body)

        assert api_client.post(
            "/api/payments/webhook/", data=body, content_type="application/json", HTTP_X_COMMERCEHUB_SIGNATURE=sig
        ).status_code == 200
        assert api_client.post(
            "/api/payments/webhook/", data=body, content_type="application/json", HTTP_X_COMMERCEHUB_SIGNATURE=sig
        ).status_code == 200

        inv = Inventory.objects.get(product=product)
        assert inv.on_hand == 5
        assert inv.reserved == 0
        assert inv.available == 5
        assert Order.objects.get(id=order["id"]).status == OrderStatus.PAYMENT_FAILED
        assert Payment.objects.get(id=payment["id"]).status == PaymentStatus.FAILED

    def test_partial_and_full_refunds_track_separately(
        self, auth_client, admin_user, customer_user, make_product, make_address
    ):
        product = make_product(price=Decimal("60.00"), stock=5)
        addr = make_address(customer_user)
        cust = auth_client(customer_user)
        admin = auth_client(admin_user)

        order, payment = self._create_order_and_payment(cust, product, addr, key_prefix="ref")
        sim = cust.post(f"/api/payments/{payment['id']}/simulate/", {"outcome": "success"}, format="json")
        assert sim.status_code == 200

        total = Decimal(payment["amount"])
        half = (total / 2).quantize(Decimal("0.01"))
        remainder = total - half

        # Partial refund keeps Order CONFIRMED while Payment becomes PARTIALLY_REFUNDED
        r1 = admin.post(
            f"/api/payments/{payment['id']}/refund/",
            {"amount": str(half), "reason": "Partial goodwill refund"},
            format="json",
        )
        assert r1.status_code == 201
        assert Payment.objects.get(id=payment["id"]).status == PaymentStatus.PARTIALLY_REFUNDED
        assert Order.objects.get(id=order["id"]).status == OrderStatus.CONFIRMED

        # Remaining refund marks Payment REFUNDED and transitions Order to REFUNDED
        r2 = admin.post(
            f"/api/payments/{payment['id']}/refund/",
            {"amount": str(remainder), "reason": "Remaining refund"},
            format="json",
        )
        assert r2.status_code == 201
        assert Payment.objects.get(id=payment["id"]).status == PaymentStatus.REFUNDED
        assert Order.objects.get(id=order["id"]).status == OrderStatus.REFUNDED

    def test_expired_reservation_commits_release_and_cancellation_on_payment_initiation(
        self, auth_client, customer_user, other_customer, make_product, make_address
    ):
        product = make_product(price=Decimal("45.00"), stock=5)
        addr = make_address(customer_user)
        other_addr = make_address(other_customer)
        cust = auth_client(customer_user)

        cust.post("/api/cart/items/", {"product_id": product.id, "quantity": 2}, format="json")
        order_resp = cust.post(
            "/api/checkout/",
            {"shipping_address_id": addr.id},
            HTTP_IDEMPOTENCY_KEY="expired-pay-checkout",
            format="json",
        )
        assert order_resp.status_code == 201
        order_id = order_resp.data["id"]

        inv = Inventory.objects.get(product=product)
        assert inv.on_hand == 5
        assert inv.reserved == 2
        assert inv.available == 3

        # Simulate reservation TTL expiration before payment initiation
        expired_at = timezone.now() - timedelta(minutes=5)
        Order.objects.filter(id=order_id).update(reservation_expires_at=expired_at)
        StockReservation.objects.filter(order_id=order_id).update(expires_at=expired_at)

        # Initiating payment must reject the expired order AND persist stock release + cancellation
        pay_resp = cust.post(
            "/api/payments/initiate/",
            {"order_id": order_id},
            HTTP_IDEMPOTENCY_KEY="expired-pay-init",
            format="json",
        )
        assert pay_resp.status_code == 400
        assert pay_resp.data["error"]["code"] == "payment_error"
        assert "expired" in pay_resp.data["error"]["message"].lower()

        inv.refresh_from_db()
        assert inv.on_hand == 5
        assert inv.reserved == 0
        assert inv.available == 5

        order = Order.objects.get(id=order_id)
        assert order.status == OrderStatus.CANCELLED
        assert order.status_history.filter(to_status=OrderStatus.CANCELLED).exists()

        reservation = StockReservation.objects.get(order_id=order_id)
        assert reservation.status == ReservationStatus.EXPIRED
        assert reservation.released_at is not None

        assert InventoryMovement.objects.filter(
            inventory=inv,
            movement_type=MovementType.RESERVATION_EXPIRED,
            reference_id=order.order_number,
        ).exists()
        assert Payment.objects.filter(order_id=order_id).count() == 0

        # Another customer can now purchase all 5 units immediately
        other_client = auth_client(other_customer)
        add_resp = other_client.post("/api/cart/items/", {"product_id": product.id, "quantity": 5}, format="json")
        assert add_resp.status_code == 201
        checkout_resp = other_client.post(
            "/api/checkout/",
            {"shipping_address_id": other_addr.id},
            HTTP_IDEMPOTENCY_KEY="reclaimed-stock-checkout",
            format="json",
        )
        assert checkout_resp.status_code == 201

    def test_cancelling_confirmed_order_restocks_and_auto_refunds_payment_once(
        self, auth_client, customer_user, make_product, make_address
    ):
        product = make_product(price=Decimal("50.00"), stock=10)
        addr = make_address(customer_user)
        cust = auth_client(customer_user)

        order, payment = self._create_order_and_payment(cust, product, addr, key_prefix="cancel-paid")
        assert cust.post(f"/api/payments/{payment['id']}/simulate/", {"outcome": "success"}, format="json").status_code == 200

        inv = Inventory.objects.get(product=product)
        assert inv.on_hand == 8
        assert inv.reserved == 0
        assert Order.objects.get(id=order["id"]).status == OrderStatus.CONFIRMED
        assert Payment.objects.get(id=payment["id"]).status == PaymentStatus.SUCCEEDED

        # Cancelling the confirmed order must restock inventory AND automatically refund the payment
        cancel_resp = cust.post(
            f"/api/orders/{order['id']}/cancel/",
            {"reason": "Changed mind before dispatch"},
            format="json",
        )
        assert cancel_resp.status_code == 200
        assert cancel_resp.data["status"] == OrderStatus.CANCELLED

        inv.refresh_from_db()
        assert inv.on_hand == 10
        assert inv.reserved == 0
        assert inv.available == 10

        pay_obj = Payment.objects.get(id=payment["id"])
        assert pay_obj.status == PaymentStatus.REFUNDED
        refunds = list(Refund.objects.filter(payment=pay_obj))
        assert len(refunds) == 1
        assert refunds[0].amount == pay_obj.amount
        assert refunds[0].status == RefundStatus.SUCCEEDED
        assert refunds[0].initiated_by == customer_user

        # Calling cancel a second time is strictly idempotent (no duplicate restock or duplicate refund)
        second_cancel = cust.post(f"/api/orders/{order['id']}/cancel/", format="json")
        assert second_cancel.status_code == 200
        inv.refresh_from_db()
        assert inv.on_hand == 10
        assert Refund.objects.filter(payment=pay_obj).count() == 1

    def test_cancelling_partially_refunded_order_refunds_only_remaining_balance(
        self, auth_client, admin_user, customer_user, make_product, make_address
    ):
        product = make_product(price=Decimal("60.00"), stock=5)
        addr = make_address(customer_user)
        cust = auth_client(customer_user)
        admin = auth_client(admin_user)

        order, payment = self._create_order_and_payment(cust, product, addr, key_prefix="cancel-part")
        assert cust.post(f"/api/payments/{payment['id']}/simulate/", {"outcome": "success"}, format="json").status_code == 200

        partial_amount = Decimal("25.00")
        assert admin.post(
            f"/api/payments/{payment['id']}/refund/",
            {"amount": str(partial_amount), "reason": "Partial adjustment"},
            format="json",
        ).status_code == 201
        assert Payment.objects.get(id=payment["id"]).status == PaymentStatus.PARTIALLY_REFUNDED

        # Cancelling now must refund only the remaining balance (not double-refund $25)
        assert admin.post(
            f"/api/orders/{order['id']}/cancel/",
            {"reason": "Cancelled before packing"},
            format="json",
        ).status_code == 200

        pay_obj = Payment.objects.get(id=payment["id"])
        assert pay_obj.status == PaymentStatus.REFUNDED
        refunds = list(Refund.objects.filter(payment=pay_obj).order_by("id"))
        assert len(refunds) == 2
        assert refunds[0].amount == partial_amount
        assert refunds[1].amount == pay_obj.amount - partial_amount
        assert sum(r.amount for r in refunds) == pay_obj.amount
        assert Inventory.objects.get(product=product).on_hand == 5

    def test_late_payment_webhook_after_order_expired_and_cancelled_triggers_compensation_refund(
        self, api_client, auth_client, customer_user, make_product, make_address
    ):
        product = make_product(price=Decimal("50.00"), stock=5)
        addr = make_address(customer_user)
        order, payment = self._create_order_and_payment(
            auth_client(customer_user), product, addr, key_prefix="late-after-cancel"
        )

        # Reservation expires and sweeper cancels the order & releases reserved stock
        expired_at = timezone.now() - timedelta(minutes=10)
        Order.objects.filter(id=order["id"]).update(reservation_expires_at=expired_at)
        StockReservation.objects.filter(order_id=order["id"]).update(expires_at=expired_at)
        assert release_expired_reservations() == 1
        assert Order.objects.get(id=order["id"]).status == OrderStatus.CANCELLED
        assert Inventory.objects.get(product=product).available == 5

        # Late payment.succeeded webhook arrives after order was already cancelled
        body = json.dumps(
            {
                "event_id": "evt_late_after_cancel_1",
                "event_type": "payment.succeeded",
                "transaction_reference": payment["transaction_reference"],
                "amount": payment["amount"],
                "currency": payment["currency"],
            }
        ).encode("utf-8")
        sig = compute_webhook_signature(body)

        resp = api_client.post(
            "/api/payments/webhook/",
            data=body,
            content_type="application/json",
            HTTP_X_COMMERCEHUB_SIGNATURE=sig,
        )
        assert resp.status_code == 200
        assert resp.data["newly_processed"] is True
        assert resp.data["late_payment_compensated"] is True
        assert resp.data["compensation_refund_reference"] is not None

        # Order stays CANCELLED, inventory untouched, payment automatically REFUNDED
        assert Order.objects.get(id=order["id"]).status == OrderStatus.CANCELLED
        inv = Inventory.objects.get(product=product)
        assert inv.on_hand == 5
        assert inv.reserved == 0

        pay_obj = Payment.objects.get(id=payment["id"])
        assert pay_obj.status == PaymentStatus.REFUNDED
        assert Refund.objects.filter(payment=pay_obj, status=RefundStatus.SUCCEEDED).count() == 1

        # Replaying the exact same late webhook event must NOT duplicate the refund
        replay = api_client.post(
            "/api/payments/webhook/",
            data=body,
            content_type="application/json",
            HTTP_X_COMMERCEHUB_SIGNATURE=sig,
        )
        assert replay.status_code == 200
        assert replay.data["already_processed"] is True
        assert Refund.objects.filter(payment=pay_obj).count() == 1

    def test_late_payment_webhook_when_reservation_expired_before_sweeper_cancels_and_compensates(
        self, api_client, auth_client, customer_user, make_product, make_address
    ):
        product = make_product(price=Decimal("40.00"), stock=5)
        addr = make_address(customer_user)
        order, payment = self._create_order_and_payment(
            auth_client(customer_user), product, addr, key_prefix="late-unreclaimed"
        )

        # Reservation TTL passes, but sweeper has not run yet (order is still PENDING)
        expired_at = timezone.now() - timedelta(minutes=5)
        Order.objects.filter(id=order["id"]).update(reservation_expires_at=expired_at)
        StockReservation.objects.filter(order_id=order["id"]).update(expires_at=expired_at)

        body = json.dumps(
            {
                "event_id": "evt_late_unreclaimed_1",
                "event_type": "payment.succeeded",
                "transaction_reference": payment["transaction_reference"],
                "amount": payment["amount"],
                "currency": payment["currency"],
            }
        ).encode("utf-8")
        sig = compute_webhook_signature(body)

        resp = api_client.post(
            "/api/payments/webhook/",
            data=body,
            content_type="application/json",
            HTTP_X_COMMERCEHUB_SIGNATURE=sig,
        )
        assert resp.status_code == 200
        assert resp.data["late_payment_compensated"] is True

        # Expired hold released, order cancelled, payment compensated with full refund
        inv = Inventory.objects.get(product=product)
        assert inv.on_hand == 5
        assert inv.reserved == 0
        assert inv.available == 5
        assert StockReservation.objects.get(order_id=order["id"]).status == ReservationStatus.EXPIRED
        assert Order.objects.get(id=order["id"]).status == OrderStatus.CANCELLED
        pay_obj = Payment.objects.get(id=payment["id"])
        assert pay_obj.status == PaymentStatus.REFUNDED
        assert Refund.objects.filter(payment=pay_obj, amount=pay_obj.amount).count() == 1

    def test_duplicate_second_payment_webhook_on_confirmed_order_auto_refunds(
        self, api_client, auth_client, customer_user, make_product, make_address
    ):
        product = make_product(price=Decimal("50.00"), stock=5)
        addr = make_address(customer_user)
        cust = auth_client(customer_user)

        order, p1 = self._create_order_and_payment(cust, product, addr, key_prefix="dup-pay-1")
        # Initiate a second payment attempt before the first settles
        p2 = cust.post(
            "/api/payments/initiate/",
            {"order_id": order["id"]},
            HTTP_IDEMPOTENCY_KEY="dup-pay-2",
            format="json",
        )
        assert p2.status_code == 201
        p2_ref = p2.data["transaction_reference"]

        # First payment succeeds -> confirms order and commits 2 units
        assert cust.post(f"/api/payments/{p1['id']}/simulate/", {"outcome": "success"}, format="json").status_code == 200
        assert Order.objects.get(id=order["id"]).status == OrderStatus.CONFIRMED
        assert Inventory.objects.get(product=product).on_hand == 3

        # Second payment's success webhook also arrives -> must auto-refund P2 without touching inventory or order
        body = json.dumps(
            {
                "event_id": "evt_dup_capture_p2",
                "event_type": "payment.succeeded",
                "transaction_reference": p2_ref,
                "amount": p2.data["amount"],
                "currency": p2.data["currency"],
            }
        ).encode("utf-8")
        sig = compute_webhook_signature(body)
        resp = api_client.post(
            "/api/payments/webhook/",
            data=body,
            content_type="application/json",
            HTTP_X_COMMERCEHUB_SIGNATURE=sig,
        )
        assert resp.status_code == 200
        assert resp.data["late_payment_compensated"] is True

        assert Order.objects.get(id=order["id"]).status == OrderStatus.CONFIRMED
        assert Inventory.objects.get(product=product).on_hand == 3
        assert Payment.objects.get(id=p1["id"]).status == PaymentStatus.SUCCEEDED
        assert Payment.objects.get(transaction_reference=p2_ref).status == PaymentStatus.REFUNDED
        assert Refund.objects.filter(payment__transaction_reference=p2_ref).count() == 1

    def test_webhook_rejects_missing_or_malformed_amount_and_currency(
        self, api_client, auth_client, customer_user, make_product, make_address
    ):
        product = make_product(price=Decimal("50.00"), stock=5)
        addr = make_address(customer_user)
        order, payment = self._create_order_and_payment(
            auth_client(customer_user), product, addr, key_prefix="schema-check"
        )
        tx_ref = payment["transaction_reference"]

        invalid_payloads = [
            ["not", "an", "object"],
            {"event_id": "evt_no_amt", "event_type": "payment.succeeded", "transaction_reference": tx_ref, "currency": "USD"},
            {"event_id": "evt_no_cur", "event_type": "payment.succeeded", "transaction_reference": tx_ref, "amount": payment["amount"]},
            {"event_id": "evt_bad_amt", "event_type": "payment.succeeded", "transaction_reference": tx_ref, "amount": "abc", "currency": "USD"},
            {"event_id": "evt_nan_amt", "event_type": "payment.succeeded", "transaction_reference": tx_ref, "amount": "NaN", "currency": "USD"},
            {"event_id": "evt_bool_amt", "event_type": "payment.succeeded", "transaction_reference": tx_ref, "amount": True, "currency": "USD"},
            {"event_id": "evt_neg_amt", "event_type": "payment.succeeded", "transaction_reference": tx_ref, "amount": "-10.00", "currency": "USD"},
            {"event_id": "evt_prec_amt", "event_type": "payment.succeeded", "transaction_reference": tx_ref, "amount": "10.005", "currency": "USD"},
            {"event_id": "evt_bad_cur", "event_type": "payment.succeeded", "transaction_reference": tx_ref, "amount": payment["amount"], "currency": "US12"},
        ]

        for payload in invalid_payloads:
            body = json.dumps(payload).encode("utf-8")
            sig = compute_webhook_signature(body)
            resp = api_client.post(
                "/api/payments/webhook/",
                data=body,
                content_type="application/json",
                HTTP_X_COMMERCEHUB_SIGNATURE=sig,
            )
            assert resp.status_code == 400
            assert resp.data["error"]["code"] == "payment_error"

        # Payment, order, and inventory remain untouched
        assert Payment.objects.get(id=payment["id"]).status == PaymentStatus.INITIATED
        assert Order.objects.get(id=order["id"]).status == OrderStatus.PENDING
        inv = Inventory.objects.get(product=product)
        assert inv.on_hand == 5
        assert inv.reserved == 2

    def test_webhook_rejects_amount_and_currency_mismatch(
        self, api_client, auth_client, customer_user, make_product, make_address
    ):
        product = make_product(price=Decimal("50.00"), stock=5)
        addr = make_address(customer_user)
        order, payment = self._create_order_and_payment(
            auth_client(customer_user), product, addr, key_prefix="mismatch-check"
        )
        tx_ref = payment["transaction_reference"]

        # Tampered amount (e.g. $1.00 instead of actual order total)
        bad_amount_body = json.dumps(
            {
                "event_id": "evt_wrong_amount",
                "event_type": "payment.succeeded",
                "transaction_reference": tx_ref,
                "amount": "1.00",
                "currency": "USD",
            }
        ).encode("utf-8")
        resp_amt = api_client.post(
            "/api/payments/webhook/",
            data=bad_amount_body,
            content_type="application/json",
            HTTP_X_COMMERCEHUB_SIGNATURE=compute_webhook_signature(bad_amount_body),
        )
        assert resp_amt.status_code == 400
        assert "amount mismatch" in resp_amt.data["error"]["message"].lower()

        # Tampered currency (EUR instead of USD)
        bad_currency_body = json.dumps(
            {
                "event_id": "evt_wrong_currency",
                "event_type": "payment.succeeded",
                "transaction_reference": tx_ref,
                "amount": payment["amount"],
                "currency": "EUR",
            }
        ).encode("utf-8")
        resp_cur = api_client.post(
            "/api/payments/webhook/",
            data=bad_currency_body,
            content_type="application/json",
            HTTP_X_COMMERCEHUB_SIGNATURE=compute_webhook_signature(bad_currency_body),
        )
        assert resp_cur.status_code == 400
        assert "currency mismatch" in resp_cur.data["error"]["message"].lower()

        # Payment, order, and inventory remain untouched (not confirmed or committed!)
        assert Payment.objects.get(id=payment["id"]).status == PaymentStatus.INITIATED
        assert Order.objects.get(id=order["id"]).status == OrderStatus.PENDING
        inv = Inventory.objects.get(product=product)
        assert inv.on_hand == 5
        assert inv.reserved == 2
