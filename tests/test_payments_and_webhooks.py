"""Tests for simulated payment initiation, HMAC webhook verification, idempotency, and refunds."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from apps.inventory.models import Inventory
from apps.orders.models import Order, OrderStatus
from apps.payments.models import Payment, PaymentStatus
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
