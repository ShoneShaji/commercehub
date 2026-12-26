"""Role-based and object-level permission classes enforced on every protected endpoint."""

from __future__ import annotations

from typing import Any

from rest_framework.permissions import BasePermission, SAFE_METHODS
from rest_framework.request import Request
from rest_framework.views import APIView

from apps.accounts.models import UserRole


class IsSuperAdmin(BasePermission):
    """Allows access strictly to active Super Admins."""

    def has_permission(self, request: Request, view: APIView) -> bool:
        user = request.user
        return bool(user and user.is_authenticated and user.is_active and user.is_super_admin)


class IsAdminOrSuperAdmin(BasePermission):
    """Allows access to active Admins and Super Admins."""

    def has_permission(self, request: Request, view: APIView) -> bool:
        user = request.user
        return bool(user and user.is_authenticated and user.is_active and user.is_admin_role)


class IsAdminOrReadOnly(BasePermission):
    """Public read access for catalogue endpoints; Admin/Super Admin required for writes."""

    def has_permission(self, request: Request, view: APIView) -> bool:
        if request.method in SAFE_METHODS:
            return True
        user = request.user
        return bool(user and user.is_authenticated and user.is_active and user.is_admin_role)


class IsCustomer(BasePermission):
    """Allows access to active authenticated Customers."""

    def has_permission(self, request: Request, view: APIView) -> bool:
        user = request.user
        return bool(
            user
            and user.is_authenticated
            and user.is_active
            and user.role == UserRole.CUSTOMER
        )


class IsOwnerOrAdmin(BasePermission):
    """
    Object-level permission ensuring customers can only access their own resources.

    Supports models with `.user`, `.customer`, or `.order.customer` ownership attributes.
    """

    def has_object_permission(self, request: Request, view: APIView, obj: Any) -> bool:
        user = request.user
        if not (user and user.is_authenticated and user.is_active):
            return False
        if user.is_admin_role:
            return True
        if hasattr(obj, "user_id"):
            return obj.user_id == user.id
        if hasattr(obj, "customer_id"):
            return obj.customer_id == user.id
        if hasattr(obj, "order") and hasattr(obj.order, "customer_id"):
            return obj.order.customer_id == user.id
        return obj == user


class CanManageUserAccount(BasePermission):
    """
    Object-level permission for admin user management endpoints.

    - Read-only requests are allowed for any Admin/Super Admin.
    - Only Super Admins may modify (PATCH/PUT/toggle-active) Super Admin accounts.
    """

    message = "Only Super Admins can modify Super Admin accounts."

    def has_object_permission(self, request: Request, view: APIView, obj: Any) -> bool:
        user = request.user
        if not (user and user.is_authenticated and user.is_active and user.is_admin_role):
            return False
        if request.method in SAFE_METHODS:
            return True
        if getattr(obj, "is_super_admin", False) and not user.is_super_admin:
            return False
        return True
