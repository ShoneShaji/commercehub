"""Tests for checkout idempotency, snapshots, atomic rollback, and order state transitions."""

from __future__ import annotations

from decimal import Decimal

import pytest

from apps.cart.models import CartItem
from apps.inventory.models import Inventory
from apps.orders.models import Order, OrderStatus


@pytest.mark.django_db
class TestCheckoutAndOrders:
    def test_price_and_address_snapshots_immutable_after_checkout(
        self, auth_client, customer_user, make_product, make_address
    ):
        product = make_product(name="Studio Mic", sku="MIC-1", price=Decimal("120.00"), stock=5)
        addr = make_address(customer_user, line1="100 Original Blvd", city="Austin")
        client = auth_client(customer_user)

        client.post("/api/cart/items/", {"product_id": product.id, "quantity": 1}, format="json")
        resp = client.post(
            "/api/checkout/",
            {"shipping_address_id": addr.id},
            HTTP_IDEMPOTENCY_KEY="snap-test-1",
            format="json",
        )
        assert resp.status_code == 201
        order_id = resp.data["id"]

        # Mutate product price/name AND mutate customer's saved address
        product.price = Decimal("199.00")
        product.name = "Studio Mic v2"
        product.save()
        addr.line1 = "999 Moved Away St"
        addr.city = "Seattle"
        addr.save()

        # Historical order snapshots remain completely untouched
        order_resp = client.get(f"/api/orders/{order_id}/")
        assert order_resp.status_code == 200
        assert order_resp.data["items"][0]["product_name"] == "Studio Mic"
        assert order_resp.data["items"][0]["unit_price"] == "120.00"
        assert order_resp.data["shipping_address_snapshot"]["line1"] == "100 Original Blvd"
        assert order_resp.data["shipping_address_snapshot"]["city"] == "Austin"

    def test_duplicate_checkout_idempotency_and_payload_conflict(
        self, auth_client, customer_user, make_product, make_address
    ):
        product = make_product(price=Decimal("50.00"), stock=5)
        addr = make_address(customer_user)
        client = auth_client(customer_user)

        client.post("/api/cart/items/", {"product_id": product.id, "quantity": 2}, format="json")
        payload = {"shipping_address_id": addr.id, "notes": "Leave at door"}

        first = client.post("/api/checkout/", payload, HTTP_IDEMPOTENCY_KEY="idem-key-1", format="json")
        assert first.status_code == 201

        # Exact retry returns 200 + same order, zero extra reservation
        second = client.post("/api/checkout/", payload, HTTP_IDEMPOTENCY_KEY="idem-key-1", format="json")
        assert second.status_code == 200
        assert second["X-Idempotent-Replay"] == "true"
        assert second.data["id"] == first.data["id"]
        assert Order.objects.count() == 1

        inv = Inventory.objects.get(product=product)
        assert inv.reserved == 2

        # Reusing the same idempotency key with DIFFERENT payload returns 409
        conflict = client.post(
            "/api/checkout/",
            {"shipping_address_id": addr.id, "notes": "Different note"},
            HTTP_IDEMPOTENCY_KEY="idem-key-1",
            format="json",
        )
        assert conflict.status_code == 409
        assert conflict.data["error"]["code"] == "idempotency_conflict"

    def test_checkout_fails_when_cart_item_becomes_unavailable(
        self, auth_client, customer_user, make_product, make_address
    ):
        p1 = make_product(price=Decimal("40.00"), stock=5)
        p2 = make_product(price=Decimal("30.00"), stock=5)
        addr = make_address(customer_user)
        client = auth_client(customer_user)

        client.post("/api/cart/items/", {"product_id": p1.id, "quantity": 1}, format="json")
        client.post("/api/cart/items/", {"product_id": p2.id, "quantity": 1}, format="json")

        # p2 becomes deactivated before checkout
        p2.is_active = False
        p2.save(update_fields=["is_active"])

        resp = client.post("/api/checkout/", {"shipping_address_id": addr.id}, format="json")
        assert resp.status_code == 409
        assert resp.data["error"]["code"] == "product_unavailable"
        assert Order.objects.count() == 0
        # Neither product had stock reserved
        assert Inventory.objects.get(product=p1).reserved == 0

    def test_server_error_mid_checkout_rolls_back_atomically(
        self, auth_client, customer_user, make_product, make_address, make_coupon, monkeypatch
    ):
        product = make_product(price=Decimal("100.00"), stock=5)
        addr = make_address(customer_user)
        coupon = make_coupon(code="ROLLBACK10", usage_limit=5)
        client = auth_client(customer_user)

        client.post("/api/cart/items/", {"product_id": product.id, "quantity": 1}, format="json")
        client.post("/api/cart/apply-coupon/", {"code": "ROLLBACK10"}, format="json")

        def boom(*args, **kwargs):
            raise RuntimeError("Simulated mid-checkout failure")

        monkeypatch.setattr("apps.orders.services.reserve_stock_for_order", boom)

        resp = client.post("/api/checkout/", {"shipping_address_id": addr.id}, format="json")
        assert resp.status_code == 500
        # Internal traceback must NOT leak
        assert "Simulated mid-checkout failure" not in str(resp.data)
        # Everything rolled back cleanly
        assert Order.objects.count() == 0
        coupon.refresh_from_db()
        assert coupon.times_used == 0
        assert CartItem.objects.filter(cart__user=customer_user).count() == 1

    def test_invalid_order_transitions_and_post_dispatch_cancellation_blocked(
        self, auth_client, admin_user, customer_user, make_product, make_address
    ):
        product = make_product(price=Decimal("75.00"), stock=5)
        addr = make_address(customer_user)
        cust = auth_client(customer_user)
        admin = auth_client(admin_user)

        cust.post("/api/cart/items/", {"product_id": product.id, "quantity": 1}, format="json")
        order_id = cust.post("/api/checkout/", {"shipping_address_id": addr.id}, format="json").data["id"]

        # Admin advances PENDING -> CONFIRMED -> PROCESSING -> SHIPPED
        assert admin.post(f"/api/orders/{order_id}/status/", {"status": OrderStatus.CONFIRMED}, format="json").status_code == 200
        assert admin.post(f"/api/orders/{order_id}/status/", {"status": OrderStatus.PROCESSING}, format="json").status_code == 200
        assert admin.post(f"/api/orders/{order_id}/status/", {"status": OrderStatus.SHIPPED}, format="json").status_code == 200

        # Customer CANNOT cancel a shipped order
        cancel_resp = cust.post(f"/api/orders/{order_id}/cancel/", {"reason": "Changed mind"}, format="json")
        assert cancel_resp.status_code == 409
        assert cancel_resp.data["error"]["code"] == "invalid_state_transition"

        # Admin CANNOT skip backwards from SHIPPED to PENDING
        bad_trans = admin.post(f"/api/orders/{order_id}/status/", {"status": OrderStatus.PENDING}, format="json")
        assert bad_trans.status_code == 409
