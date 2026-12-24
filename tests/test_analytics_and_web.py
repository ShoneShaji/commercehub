"""Tests for Admin Dashboard aggregations, reports, streaming CSV export, Swagger, and Web UI."""

from __future__ import annotations

from decimal import Decimal

import pytest


@pytest.mark.django_db
class TestAnalyticsDocsAndWeb:
    def test_dashboard_reports_and_csv_export(
        self, auth_client, admin_user, customer_user, make_product, make_address
    ):
        p1 = make_product(name="Desk Lamp", sku="LAMP-1", price=Decimal("100.00"), stock=3, low_stock_threshold=5)
        addr = make_address(customer_user)

        cust = auth_client(customer_user)
        cust.post("/api/cart/items/", {"product_id": p1.id, "quantity": 1}, format="json")
        order = cust.post("/api/checkout/", {"shipping_address_id": addr.id}, format="json").data
        payment = cust.post("/api/payments/initiate/", {"order_id": order["id"]}, format="json").data
        cust.post(f"/api/payments/{payment['id']}/simulate/", {"outcome": "success"}, format="json")

        admin = auth_client(admin_user)

        dash = admin.get("/api/admin/dashboard/")
        assert dash.status_code == 200
        assert dash.data["totals"]["customers"] == 1
        assert dash.data["totals"]["active_products"] == 1
        assert dash.data["totals"]["orders"] == 1
        assert Decimal(dash.data["totals"]["revenue"]) == Decimal(order["total_amount"])
        assert dash.data["totals"]["low_stock_products"] == 1

        reports = admin.get("/api/admin/reports/")
        assert reports.status_code == 200
        assert len(reports.data["best_selling_products"]) == 1
        assert reports.data["best_selling_products"][0]["sku"] == "LAMP-1"
        assert len(reports.data["top_categories"]) == 1
        assert len(reports.data["daily_sales"]) == 1
        assert len(reports.data["monthly_revenue"]) == 1

        csv_resp = admin.get("/api/admin/reports/orders/export/")
        assert csv_resp.status_code == 200
        assert "text/csv" in csv_resp["Content-Type"]
        body = b"".join(csv_resp.streaming_content).decode("utf-8")
        assert "Order Number" in body
        assert order["order_number"] in body

    def test_health_openapi_schema_and_web_views(self, api_client, client, customer_user, admin_user, make_product):
        make_product(name="Headset", sku="HD-1", price=Decimal("99.00"), stock=10)

        assert api_client.get("/health/").status_code == 200
        assert api_client.get("/api/health/").status_code == 200
        assert api_client.get("/api/schema/").status_code == 200
        assert api_client.get("/api/docs/").status_code == 200

        # Public catalog renders
        assert client.get("/").status_code == 200

        # Customer cannot access /dashboard/
        client.force_login(customer_user)
        dash_redirect = client.get("/dashboard/")
        assert dash_redirect.status_code == 302

        # Admin can access /dashboard/
        client.force_login(admin_user)
        assert client.get("/dashboard/").status_code == 200
        assert client.get("/dashboard/inventory/").status_code == 200
        assert client.get("/dashboard/orders/").status_code == 200
