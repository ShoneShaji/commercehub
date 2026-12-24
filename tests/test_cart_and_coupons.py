"""Tests for shopping cart server-side calculations, stock checks, and coupon validation."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.cart.models import DiscountType


@pytest.mark.django_db
class TestCartAndCoupons:
    def test_cart_quantity_exceeds_stock_rejected(self, auth_client, customer_user, make_product):
        product = make_product(stock=2, price=Decimal("40.00"))
        client = auth_client(customer_user)

        resp = client.post("/api/cart/items/", {"product_id": product.id, "quantity": 3}, format="json")
        assert resp.status_code == 409
        assert resp.data["error"]["code"] == "insufficient_stock"

    def test_server_side_price_recalculation_and_coupon_rules(
        self, auth_client, customer_user, make_product, make_coupon
    ):
        product = make_product(price=Decimal("60.00"), stock=10)
        make_coupon(
            code="VIP20",
            discount_type=DiscountType.PERCENTAGE,
            discount_value=Decimal("20.00"),
            min_order_value=Decimal("100.00"),
            max_discount_amount=Decimal("20.00"),
        )
        client = auth_client(customer_user)

        # Add 1 item ($60) -> coupon fails min order value
        client.post("/api/cart/items/", {"product_id": product.id, "quantity": 1}, format="json")
        bad_coupon = client.post("/api/cart/apply-coupon/", {"code": "VIP20"}, format="json")
        assert bad_coupon.status_code == 400
        assert bad_coupon.data["error"]["code"] == "invalid_coupon"

        # Add another item -> subtotal $120 -> 20% = $24 capped at $20
        client.post("/api/cart/items/", {"product_id": product.id, "quantity": 1}, format="json")
        good_coupon = client.post("/api/cart/apply-coupon/", {"code": "vip20"}, format="json")
        assert good_coupon.status_code == 200
        assert good_coupon.data["subtotal"] == "120.00"
        assert good_coupon.data["discount_amount"] == "20.00"
        # Taxable = $100 -> tax 8% = $8.00, shipping free (>= $100) -> total $108.00
        assert good_coupon.data["tax_amount"] == "8.00"
        assert good_coupon.data["shipping_amount"] == "0.00"
        assert good_coupon.data["total_amount"] == "108.00"

        # If admin changes catalog price, cart recalculates immediately on server
        product.price = Decimal("75.00")
        product.save(update_fields=["price"])
        cart_resp = client.get("/api/cart/")
        assert cart_resp.data["subtotal"] == "150.00"

    def test_expired_and_usage_exhausted_coupons_rejected(
        self, auth_client, customer_user, make_product, make_coupon
    ):
        now = timezone.now()
        product = make_product(price=Decimal("100.00"), stock=5)
        make_coupon(
            code="EXPIRED",
            valid_from=now - timedelta(days=10),
            valid_until=now - timedelta(days=1),
        )
        exhausted = make_coupon(code="LIMIT1", usage_limit=1)
        exhausted.times_used = 1
        exhausted.save(update_fields=["times_used"])

        client = auth_client(customer_user)
        client.post("/api/cart/items/", {"product_id": product.id, "quantity": 1}, format="json")

        assert client.post("/api/cart/apply-coupon/", {"code": "EXPIRED"}, format="json").status_code == 400
        assert client.post("/api/cart/apply-coupon/", {"code": "LIMIT1"}, format="json").status_code == 400
