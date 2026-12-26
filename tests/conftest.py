"""Shared pytest fixtures for CommerceHub test suite."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Callable

import pytest
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from apps.accounts.models import Address, User, UserRole
from apps.cart.models import Coupon, DiscountType
from apps.catalog.models import Category, Product
from apps.inventory.services import adjust_stock


@pytest.fixture(autouse=True)
def clear_throttle_cache():
    """Ensure DRF rate-limit buckets do not bleed between independent test cases."""
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def api_client() -> APIClient:
    return APIClient()


@pytest.fixture
def auth_client() -> Callable[[User], APIClient]:
    def _make(user: User) -> APIClient:
        client = APIClient()
        token = str(RefreshToken.for_user(user).access_token)
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        return client

    return _make


@pytest.fixture
def customer_user(db) -> User:
    return User.objects.create_user(
        email="alice@example.com",
        password="StrongPassword123!",
        full_name="Alice Customer",
        role=UserRole.CUSTOMER,
    )


@pytest.fixture
def other_customer(db) -> User:
    return User.objects.create_user(
        email="bob@example.com",
        password="StrongPassword123!",
        full_name="Bob Customer",
        role=UserRole.CUSTOMER,
    )


@pytest.fixture
def admin_user(db) -> User:
    return User.objects.create_user(
        email="admin@example.com",
        password="AdminPassword123!",
        full_name="Admin User",
        role=UserRole.ADMIN,
    )


@pytest.fixture
def super_admin(db) -> User:
    return User.objects.create_superuser(
        email="superadmin@example.com",
        password="SuperPassword123!",
        full_name="Super Admin",
    )


@pytest.fixture
def category(db) -> Category:
    return Category.objects.create(name="Electronics", slug="electronics")


@pytest.fixture
def subcategory(db, category: Category) -> Category:
    return Category.objects.create(name="Headphones", slug="headphones", parent=category)


@pytest.fixture
def make_product(db, category: Category, admin_user: User) -> Callable[..., Product]:
    counter = {"n": 0}

    def _make(
        *,
        name: str | None = None,
        sku: str | None = None,
        price: Decimal = Decimal("50.00"),
        stock: int = 10,
        low_stock_threshold: int = 5,
        cat: Category | None = None,
        is_active: bool = True,
    ) -> Product:
        counter["n"] += 1
        n = counter["n"]
        product = Product.objects.create(
            name=name or f"Test Product {n}",
            sku=sku or f"SKU-TEST-{n:04d}",
            category=cat or category,
            price=price,
            is_active=is_active,
        )
        if stock > 0:
            adjust_stock(
                product_id=product.id,
                quantity_delta=stock,
                reason="Test fixture initial stock",
                actor=admin_user,
                low_stock_threshold=low_stock_threshold,
            )
        elif low_stock_threshold != 5:
            product.inventory.low_stock_threshold = low_stock_threshold
            product.inventory.save(update_fields=["low_stock_threshold"])
        product.refresh_from_db()
        return product

    return _make


@pytest.fixture
def make_address(db) -> Callable[..., Address]:
    def _make(user: User, **kwargs) -> Address:
        defaults = {
            "label": "Home",
            "recipient_name": user.full_name,
            "phone": "555-1234",
            "line1": "100 Main Street",
            "city": "Austin",
            "state": "TX",
            "postal_code": "78701",
            "country": "US",
            "is_default": True,
        }
        defaults.update(kwargs)
        return Address.objects.create(user=user, **defaults)

    return _make


@pytest.fixture
def make_coupon(db) -> Callable[..., Coupon]:
    def _make(
        *,
        code: str = "SAVE10",
        discount_type: str = DiscountType.PERCENTAGE,
        discount_value: Decimal = Decimal("10.00"),
        min_order_value: Decimal = Decimal("0.00"),
        max_discount_amount: Decimal | None = None,
        usage_limit: int | None = None,
        valid_from=None,
        valid_until=None,
        is_active: bool = True,
    ) -> Coupon:
        now = timezone.now()
        return Coupon.objects.create(
            code=code,
            discount_type=discount_type,
            discount_value=discount_value,
            min_order_value=min_order_value,
            max_discount_amount=max_discount_amount,
            usage_limit=usage_limit,
            valid_from=valid_from or (now - timedelta(days=1)),
            valid_until=valid_until or (now + timedelta(days=30)),
            is_active=is_active,
        )

    return _make
