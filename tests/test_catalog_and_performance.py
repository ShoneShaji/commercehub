"""Tests for product/SKU validation, category hierarchy, filtering, deactivation, and N+1 query prevention."""

from __future__ import annotations

from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from apps.catalog.models import Category, Product


@pytest.mark.django_db
class TestCatalogAndPerformance:
    def test_sku_uniqueness_and_non_negative_price(self, auth_client, admin_user, category, make_product):
        make_product(sku="UNIQUE-SKU-1", price=Decimal("25.00"))
        client = auth_client(admin_user)

        dup = client.post(
            "/api/products/",
            {"name": "Dup", "sku": "unique-sku-1", "category": category.id, "price": "15.00"},
            format="json",
        )
        assert dup.status_code == 400

        neg = client.post(
            "/api/products/",
            {"name": "Negative", "sku": "NEG-1", "category": category.id, "price": "-5.00"},
            format="json",
        )
        assert neg.status_code == 400

    def test_category_cycle_prevention(self, category, subcategory):
        category.parent = subcategory
        with pytest.raises(ValidationError):
            category.save()

    def test_search_category_hierarchy_filter_sort_and_pagination(
        self, api_client, category, subcategory, make_product
    ):
        p1 = make_product(name="Alpha Headset", sku="ALP-1", price=Decimal("100.00"), cat=subcategory, stock=5)
        p2 = make_product(name="Beta Cable", sku="BET-1", price=Decimal("20.00"), cat=category, stock=0)
        p3 = make_product(name="Gamma Speaker", sku="GAM-1", price=Decimal("200.00"), cat=category, stock=3)

        # Parent category filter includes subcategory products
        resp = api_client.get(f"/api/products/?category={category.slug}&ordering=price")
        assert resp.status_code == 200
        ids = [item["id"] for item in resp.data["results"]]
        assert ids == [p2.id, p1.id, p3.id]

        # In-stock + price range filter
        resp = api_client.get("/api/products/?in_stock=true&min_price=50&max_price=150")
        assert resp.status_code == 200
        assert [item["id"] for item in resp.data["results"]] == [p1.id]

        # Search by SKU
        resp = api_client.get("/api/products/?search=GAM-1")
        assert resp.status_code == 200
        assert len(resp.data["results"]) == 1
        assert resp.data["results"][0]["sku"] == "GAM-1"

    def test_product_list_avoids_n_plus_1_queries(
        self, api_client, make_product, django_assert_max_num_queries
    ):
        for i in range(25):
            make_product(name=f"Bulk Item {i}", sku=f"BULK-{i:04d}", price=Decimal("19.99"), stock=10)

        # Constant query count (COUNT + paginated SELECT with JOINed category & inventory)
        with django_assert_max_num_queries(4):
            resp = api_client.get("/api/products/?page_size=20")
        assert resp.status_code == 200
        assert resp.data["count"] == 25
        assert len(resp.data["results"]) == 20

    def test_deactivating_product_hides_from_public_without_destroying_orders(
        self, auth_client, admin_user, customer_user, make_product, make_address
    ):
        product = make_product(name="Vintage Lamp", sku="VINT-1", price=Decimal("80.00"), stock=5)
        addr = make_address(customer_user)

        cust = auth_client(customer_user)
        cust.post("/api/cart/items/", {"product_id": product.id, "quantity": 2}, format="json")
        order_resp = cust.post("/api/checkout/", {"shipping_address_id": addr.id}, format="json")
        assert order_resp.status_code == 201
        order_id = order_resp.data["id"]

        # Admin deactivates product
        admin = auth_client(admin_user)
        assert admin.delete(f"/api/products/{product.id}/").status_code == 204
        assert Product.objects.get(id=product.id).is_active is False

        # Public catalog hides deactivated product
        pub = cust.get("/api/products/")
        assert all(item["id"] != product.id for item in pub.data["results"])

        # Historical order still retains product snapshot intact
        hist = cust.get(f"/api/orders/{order_id}/")
        assert hist.status_code == 200
        assert hist.data["items"][0]["product_name"] == "Vintage Lamp"
        assert hist.data["items"][0]["unit_price"] == "80.00"
