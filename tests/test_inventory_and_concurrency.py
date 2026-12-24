"""Tests for inventory reservation, concurrency protection, exact-once release, and admin adjustments."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
import threading

import pytest
from django.db import close_old_connections
from django.utils import timezone

from apps.accounts.models import Address, User, UserRole
from apps.cart.services import add_to_cart
from apps.catalog.models import Category, Product
from apps.common.exceptions import InsufficientStockError
from apps.inventory.models import Inventory, InventoryMovement, ReservationStatus, StockReservation
from apps.inventory.services import adjust_stock, release_expired_reservations
from apps.orders.models import Order, OrderStatus
from apps.orders.services import cancel_order, checkout_cart


@pytest.mark.django_db
class TestInventoryRules:
    def test_order_cancellation_releases_stock_exactly_once(
        self, auth_client, customer_user, make_product, make_address
    ):
        product = make_product(stock=5, price=Decimal("50.00"))
        addr = make_address(customer_user)
        client = auth_client(customer_user)

        client.post("/api/cart/items/", {"product_id": product.id, "quantity": 3}, format="json")
        order_id = client.post("/api/checkout/", {"shipping_address_id": addr.id}, format="json").data["id"]

        inv = Inventory.objects.get(product=product)
        assert inv.on_hand == 5
        assert inv.reserved == 3
        assert inv.available == 2

        # First cancellation releases 3 units
        assert client.post(f"/api/orders/{order_id}/cancel/", format="json").status_code == 200
        inv.refresh_from_db()
        assert inv.on_hand == 5
        assert inv.reserved == 0
        assert inv.available == 5

        # Second cancellation is an idempotent no-op (stock NOT double-released!)
        assert client.post(f"/api/orders/{order_id}/cancel/", format="json").status_code == 200
        inv.refresh_from_db()
        assert inv.on_hand == 5
        assert inv.reserved == 0
        assert StockReservation.objects.get(order_id=order_id).status == ReservationStatus.RELEASED

    def test_admin_cannot_reduce_on_hand_below_reserved_during_checkout(
        self, auth_client, admin_user, customer_user, make_product, make_address
    ):
        product = make_product(stock=5)
        addr = make_address(customer_user)
        cust = auth_client(customer_user)
        admin = auth_client(admin_user)

        # Customer reserves 4 units during checkout
        cust.post("/api/cart/items/", {"product_id": product.id, "quantity": 4}, format="json")
        assert cust.post("/api/checkout/", {"shipping_address_id": addr.id}, format="json").status_code == 201

        # Admin tries to remove 2 units (would drop on_hand to 3 < reserved 4) -> blocked!
        bad_adj = admin.post(
            "/api/admin/inventory/adjust/",
            {"product_id": product.id, "quantity_delta": -2, "reason": "Damaged units"},
            format="json",
        )
        assert bad_adj.status_code == 409

        # Admin removing 1 unit (on_hand becomes 4 == reserved 4) -> allowed and audited!
        ok_adj = admin.post(
            "/api/admin/inventory/adjust/",
            {"product_id": product.id, "quantity_delta": -1, "reason": "Damaged 1 unit"},
            format="json",
        )
        assert ok_adj.status_code == 200
        assert ok_adj.data["on_hand"] == 4
        assert ok_adj.data["reserved"] == 4
        assert ok_adj.data["available"] == 0

        # Audit ledger logged the adjustment with actor & reason
        mov = InventoryMovement.objects.filter(inventory__product=product).first()
        assert mov is not None
        assert mov.actor == admin_user
        assert mov.reason == "Damaged 1 unit"

    def test_expired_reservation_automatically_reclaimed(
        self, auth_client, customer_user, make_product, make_address
    ):
        product = make_product(stock=1)
        addr = make_address(customer_user)
        cust = auth_client(customer_user)

        cust.post("/api/cart/items/", {"product_id": product.id, "quantity": 1}, format="json")
        order_id = cust.post("/api/checkout/", {"shipping_address_id": addr.id}, format="json").data["id"]

        # Backdate reservation expiry
        StockReservation.objects.filter(order_id=order_id).update(
            expires_at=timezone.now() - timedelta(minutes=5)
        )

        released = release_expired_reservations()
        assert released == 1

        inv = Inventory.objects.get(product=product)
        assert inv.reserved == 0
        assert inv.available == 1
        assert Order.objects.get(id=order_id).status == OrderStatus.CANCELLED


@pytest.mark.django_db(transaction=True)
def test_concurrent_purchases_for_final_unit_prevent_overselling():
    """
    Two customers simultaneously attempt to buy the LAST remaining unit of a product.
    Guarantees exactly ONE order succeeds, ONE fails with InsufficientStockError,
    and on_hand/reserved invariants are never violated.
    """
    cat = Category.objects.create(name="Limited", slug="limited-concurrency")
    product = Product.objects.create(
        name="Last Unit Gadget",
        sku="LAST-UNIT-1",
        category=cat,
        price=Decimal("99.00"),
    )
    adjust_stock(product_id=product.id, quantity_delta=1, reason="Single unit available")

    u1 = User.objects.create_user(email="race1@example.com", password="Password123!", full_name="Race One", role=UserRole.CUSTOMER)
    u2 = User.objects.create_user(email="race2@example.com", password="Password123!", full_name="Race Two", role=UserRole.CUSTOMER)

    a1 = Address.objects.create(
        user=u1, label="Home", recipient_name="Race One", line1="1 St", city="NY", state="NY", postal_code="10001", country="US"
    )
    a2 = Address.objects.create(
        user=u2, label="Home", recipient_name="Race Two", line1="2 St", city="NY", state="NY", postal_code="10002", country="US"
    )

    add_to_cart(user=u1, product_id=product.id, quantity=1)
    add_to_cart(user=u2, product_id=product.id, quantity=1)

    barrier = threading.Barrier(2)

    def attempt_checkout(user: User, addr_id: int) -> str:
        close_old_connections()
        try:
            barrier.wait(timeout=5)
            checkout_cart(user=user, shipping_address_id=addr_id, idempotency_key=f"race-{user.id}")
            return "SUCCESS"
        except InsufficientStockError:
            return "OUT_OF_STOCK"
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(attempt_checkout, u1, a1.id)
        f2 = pool.submit(attempt_checkout, u2, a2.id)
        results = sorted([f1.result(), f2.result()])

    assert results == ["OUT_OF_STOCK", "SUCCESS"]
    inv = Inventory.objects.get(product=product)
    assert inv.on_hand == 1
    assert inv.reserved == 1
    assert inv.available == 0
    assert Order.objects.filter(status=OrderStatus.PENDING).count() == 1
