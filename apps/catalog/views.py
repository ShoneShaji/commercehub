"""Catalog API ViewSets with zero N+1 queries and soft-deactivation."""

from __future__ import annotations

from django.db.models import Count
from drf_spectacular.utils import extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response

from apps.accounts.permissions import IsAdminOrReadOnly, IsAdminOrSuperAdmin
from apps.catalog.filters import ProductFilter
from apps.catalog.models import Category, Product
from apps.catalog.serializers import (
    CategorySerializer,
    ProductDetailSerializer,
    ProductListSerializer,
)


@extend_schema(tags=["Catalog"])
class CategoryViewSet(viewsets.ModelViewSet):
    serializer_class = CategorySerializer
    permission_classes = [IsAdminOrReadOnly]
    search_fields = ["name", "slug", "description"]
    ordering_fields = ["name", "created_at"]
    filterset_fields = ["is_active", "parent"]

    def get_queryset(self):
        qs = Category.objects.select_related("parent").annotate(
            subcategory_count=Count("subcategories")
        )
        user = self.request.user
        if not (user.is_authenticated and user.is_admin_role):
            qs = qs.filter(is_active=True)
        return qs

    def destroy(self, request: Request, *args, **kwargs) -> Response:
        # Soft-deactivate instead of hard-deleting to preserve product/order integrity
        category = self.get_object()
        category.is_active = False
        category.save(update_fields=["is_active", "updated_at"])
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Catalog"])
class ProductViewSet(viewsets.ModelViewSet):
    """
    High-performance Product API.
    Uses `select_related('category', 'inventory')` so listing thousands of paginated products
    executes a constant number of SQL queries (zero N+1).
    """

    permission_classes = [IsAdminOrReadOnly]
    filterset_class = ProductFilter
    search_fields = ["name", "sku", "description", "category__name"]
    ordering_fields = ["price", "created_at", "name"]
    ordering = ["-created_at"]

    def get_queryset(self):
        qs = Product.objects.select_related("category", "inventory")
        user = self.request.user
        if not (user.is_authenticated and user.is_admin_role):
            qs = qs.filter(is_active=True, category__is_active=True)
        return qs

    def get_serializer_class(self):
        if self.action == "list":
            return ProductListSerializer
        return ProductDetailSerializer

    def destroy(self, request: Request, *args, **kwargs) -> Response:
        """
        Soft-deactivate product instead of deleting DB row, ensuring historical orders
        never lose catalog references.
        """
        product = self.get_object()
        product.is_active = False
        product.save(update_fields=["is_active", "updated_at"])
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["post"], permission_classes=[IsAdminOrSuperAdmin])
    def deactivate(self, request: Request, pk: str | None = None) -> Response:
        product = self.get_object()
        product.is_active = False
        product.save(update_fields=["is_active", "updated_at"])
        return Response(ProductDetailSerializer(product, context={"request": request}).data)

    @action(detail=True, methods=["post"], permission_classes=[IsAdminOrSuperAdmin])
    def activate(self, request: Request, pk: str | None = None) -> Response:
        product = self.get_object()
        product.is_active = True
        product.save(update_fields=["is_active", "updated_at"])
        return Response(ProductDetailSerializer(product, context={"request": request}).data)
