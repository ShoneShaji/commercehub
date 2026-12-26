"""Tests for authentication, JWT logout, RBAC permissions, and customer data isolation."""

from __future__ import annotations

import pytest
from django.contrib.auth.tokens import default_token_generator
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from apps.accounts.models import User, UserRole


@pytest.mark.django_db
class TestAuthAndPermissions:
    def test_register_login_profile_and_logout_blacklist(self, api_client):
        reg = api_client.post(
            "/api/auth/register/",
            {
                "email": "newuser@example.com",
                "full_name": "New User",
                "password": "SafePassword123!",
                "password_confirm": "SafePassword123!",
            },
            format="json",
        )
        assert reg.status_code == 201
        assert reg.data["user"]["role"] == UserRole.CUSTOMER
        access = reg.data["tokens"]["access"]
        refresh = reg.data["tokens"]["refresh"]

        api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        profile = api_client.get("/api/auth/profile/")
        assert profile.status_code == 200
        assert profile.data["email"] == "newuser@example.com"

        # Logout blacklists refresh token
        logout_resp = api_client.post("/api/auth/logout/", {"refresh": refresh}, format="json")
        assert logout_resp.status_code == 200

        # Reusing blacklisted refresh token fails
        refresh_resp = api_client.post("/api/auth/token/refresh/", {"refresh": refresh}, format="json")
        assert refresh_resp.status_code == 401

    def test_deactivated_account_cannot_login(self, api_client, customer_user):
        customer_user.is_active = False
        customer_user.save(update_fields=["is_active"])

        resp = api_client.post(
            "/api/auth/login/",
            {"email": customer_user.email, "password": "StrongPassword123!"},
            format="json",
        )
        assert resp.status_code == 400
        assert "deactivated" in str(resp.data).lower()

    def test_change_password_and_password_reset_flow(self, auth_client, api_client, customer_user):
        client = auth_client(customer_user)
        resp = client.post(
            "/api/auth/change-password/",
            {
                "current_password": "StrongPassword123!",
                "new_password": "EvenBetterPassword456!",
                "new_password_confirm": "EvenBetterPassword456!",
            },
            format="json",
        )
        assert resp.status_code == 200

        # Reset password confirm flow
        customer_user.refresh_from_db()
        uid = urlsafe_base64_encode(force_bytes(customer_user.pk))
        token = default_token_generator.make_token(customer_user)
        reset_resp = api_client.post(
            "/api/auth/password-reset/confirm/",
            {
                "uid": uid,
                "token": token,
                "new_password": "ResetPassword789!",
                "new_password_confirm": "ResetPassword789!",
            },
            format="json",
        )
        assert reset_resp.status_code == 200

        login_resp = api_client.post(
            "/api/auth/login/",
            {"email": customer_user.email, "password": "ResetPassword789!"},
            format="json",
        )
        assert login_resp.status_code == 200

    def test_customer_cannot_access_admin_endpoints(self, auth_client, customer_user, category):
        client = auth_client(customer_user)

        assert client.get("/api/admin/dashboard/").status_code == 403
        assert client.get("/api/admin/reports/").status_code == 403
        assert client.get("/api/admin/reports/orders/export/").status_code == 403
        assert client.get("/api/admin/inventory/").status_code == 403
        assert client.get("/api/admin/coupons/").status_code == 403
        assert (
            client.post(
                "/api/products/",
                {"name": "Hack", "sku": "HACK-1", "category": category.id, "price": "10.00"},
                format="json",
            ).status_code
            == 403
        )

    def test_customer_data_isolation_for_addresses_orders_and_payments(
        self, auth_client, customer_user, other_customer, make_address, make_product
    ):
        alice_addr = make_address(customer_user)
        product = make_product(stock=5)

        alice_client = auth_client(customer_user)
        alice_client.post("/api/cart/items/", {"product_id": product.id, "quantity": 1}, format="json")
        order_resp = alice_client.post(
            "/api/checkout/",
            {"shipping_address_id": alice_addr.id},
            HTTP_IDEMPOTENCY_KEY="alice-order-1",
            format="json",
        )
        assert order_resp.status_code == 201
        order_id = order_resp.data["id"]

        pay_resp = alice_client.post(
            "/api/payments/initiate/",
            {"order_id": order_id},
            HTTP_IDEMPOTENCY_KEY="alice-pay-1",
            format="json",
        )
        assert pay_resp.status_code == 201
        payment_id = pay_resp.data["id"]

        # Bob MUST NOT see Alice's address, order, or payment
        bob_client = auth_client(other_customer)
        assert bob_client.get(f"/api/auth/addresses/{alice_addr.id}/").status_code == 404
        assert bob_client.get(f"/api/orders/{order_id}/").status_code == 404
        assert bob_client.post(f"/api/orders/{order_id}/cancel/").status_code == 404
        assert bob_client.get(f"/api/payments/{payment_id}/").status_code == 404
        assert bob_client.post("/api/payments/initiate/", {"order_id": order_id}, format="json").status_code == 403

    def test_admin_cannot_modify_deactivate_or_demote_super_admin(
        self, auth_client, admin_user, super_admin
    ):
        client = auth_client(admin_user)
        original_name = super_admin.full_name

        # Admin must not deactivate Super Admin via PATCH or toggle-active
        assert client.patch(
            f"/api/auth/admin/users/{super_admin.id}/",
            {"is_active": False},
            format="json",
        ).status_code == 403
        assert client.post(
            f"/api/auth/admin/users/{super_admin.id}/toggle-active/",
            format="json",
        ).status_code == 403

        # Admin must not demote Super Admin or edit Super Admin profile fields via PATCH
        assert client.patch(
            f"/api/auth/admin/users/{super_admin.id}/",
            {"role": UserRole.CUSTOMER},
            format="json",
        ).status_code == 403
        assert client.patch(
            f"/api/auth/admin/users/{super_admin.id}/",
            {"full_name": "Unauthorized Edit"},
            format="json",
        ).status_code == 403

        super_admin.refresh_from_db()
        assert super_admin.is_active is True
        assert super_admin.role == UserRole.SUPER_ADMIN
        assert super_admin.full_name == original_name

    def test_only_super_admin_can_change_roles(
        self, auth_client, admin_user, super_admin, customer_user
    ):
        other_admin = User.objects.create_user(
            email="admin2@example.com",
            password="AdminPassword123!",
            full_name="Second Admin",
            role=UserRole.ADMIN,
        )
        admin_client = auth_client(admin_user)

        # Regular Admin cannot promote a customer or demote another admin
        assert admin_client.patch(
            f"/api/auth/admin/users/{customer_user.id}/",
            {"role": UserRole.ADMIN},
            format="json",
        ).status_code == 403
        assert admin_client.patch(
            f"/api/auth/admin/users/{other_admin.id}/",
            {"role": UserRole.CUSTOMER},
            format="json",
        ).status_code == 403

        # Regular Admin CAN still deactivate and reactivate a customer
        deactivate_resp = admin_client.patch(
            f"/api/auth/admin/users/{customer_user.id}/",
            {"is_active": False},
            format="json",
        )
        assert deactivate_resp.status_code == 200
        customer_user.refresh_from_db()
        assert customer_user.is_active is False

        # Super Admin CAN promote and demote users, syncing is_staff and is_superuser
        super_client = auth_client(super_admin)
        promote = super_client.patch(
            f"/api/auth/admin/users/{customer_user.id}/",
            {"role": UserRole.ADMIN, "is_active": True},
            format="json",
        )
        assert promote.status_code == 200
        customer_user.refresh_from_db()
        assert customer_user.role == UserRole.ADMIN
        assert customer_user.is_staff is True
        assert customer_user.is_superuser is False

        demote = super_client.patch(
            f"/api/auth/admin/users/{customer_user.id}/",
            {"role": UserRole.CUSTOMER},
            format="json",
        )
        assert demote.status_code == 200
        customer_user.refresh_from_db()
        assert customer_user.role == UserRole.CUSTOMER
        assert customer_user.is_staff is False
        assert customer_user.is_superuser is False

    def test_admins_cannot_deactivate_or_demote_themselves(
        self, auth_client, admin_user, super_admin
    ):
        admin_client = auth_client(admin_user)
        assert admin_client.patch(
            f"/api/auth/admin/users/{admin_user.id}/",
            {"is_active": False},
            format="json",
        ).status_code == 400
        assert admin_client.post(
            f"/api/auth/admin/users/{admin_user.id}/toggle-active/",
            format="json",
        ).status_code == 400

        super_client = auth_client(super_admin)
        assert super_client.patch(
            f"/api/auth/admin/users/{super_admin.id}/",
            {"is_active": False},
            format="json",
        ).status_code == 400
        assert super_client.patch(
            f"/api/auth/admin/users/{super_admin.id}/",
            {"role": UserRole.CUSTOMER},
            format="json",
        ).status_code == 400

        admin_user.refresh_from_db()
        super_admin.refresh_from_db()
        assert admin_user.is_active is True
        assert super_admin.is_active is True
        assert super_admin.role == UserRole.SUPER_ADMIN
