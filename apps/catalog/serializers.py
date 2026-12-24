"""Catalog serializers optimized to avoid N+1 queries via pre-joined category & inventory."""

from __future__ import annotations

from decimal import Decimal

from rest_framework import serializers

from apps.catalog.models import Category, Product


class CategorySerializer(serializers.ModelSerializer):
    parent_name = serializers.CharField(source="parent.name", read_only=True, default=None)
    subcategory_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = Category
        fields = (
            "id",
            "name",
            "slug",
            "description",
            "parent",
            "parent_name",
            "subcategory_count",
            "is_active",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "created_at", "updated_at")
        extra_kwargs = {"slug": {"required": False}}

    def validate(self, attrs: dict) -> dict:
        parent = attrs.get("parent", getattr(self.instance, "parent", None))
        if self.instance and parent is not None:
            if parent.pk == self.instance.pk:
                raise serializers.ValidationError({"parent": "A category cannot be its own parent."})
            ancestor = parent
            visited = {self.instance.pk}
            while ancestor is not None:
                if ancestor.pk in visited:
                    raise serializers.ValidationError({"parent": "Circular category hierarchy detected."})
                visited.add(ancestor.pk)
                ancestor = ancestor.parent
        return attrs


class ProductListSerializer(serializers.ModelSerializer):
    """Lightweight product representation optimized for high-volume catalog listing."""

    category_name = serializers.CharField(source="category.name", read_only=True)
    category_slug = serializers.CharField(source="category.slug", read_only=True)
    available_stock = serializers.SerializerMethodField()
    in_stock = serializers.SerializerMethodField()
    display_image = serializers.CharField(source="display_image_url", read_only=True)

    class Meta:
        model = Product
        fields = (
            "id",
            "name",
            "slug",
            "sku",
            "category",
            "category_name",
            "category_slug",
            "price",
            "display_image",
            "available_stock",
            "in_stock",
            "is_active",
            "created_at",
        )

    def get_available_stock(self, obj: Product) -> int:
        inv = getattr(obj, "inventory", None)
        return inv.available if inv is not None else 0

    def get_in_stock(self, obj: Product) -> bool:
        return self.get_available_stock(obj) > 0


class ProductDetailSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(source="category.name", read_only=True)
    on_hand = serializers.SerializerMethodField()
    reserved = serializers.SerializerMethodField()
    available_stock = serializers.SerializerMethodField()
    in_stock = serializers.SerializerMethodField()
    display_image = serializers.CharField(source="display_image_url", read_only=True)
    initial_stock = serializers.IntegerField(write_only=True, required=False, min_value=0)

    class Meta:
        model = Product
        fields = (
            "id",
            "name",
            "slug",
            "sku",
            "category",
            "category_name",
            "description",
            "price",
            "image",
            "image_url",
            "display_image",
            "is_active",
            "on_hand",
            "reserved",
            "available_stock",
            "in_stock",
            "initial_stock",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "created_at", "updated_at")
        extra_kwargs = {"slug": {"required": False}}

    def get_on_hand(self, obj: Product) -> int:
        request = self.context.get("request")
        inv = getattr(obj, "inventory", None)
        if request and request.user.is_authenticated and request.user.is_admin_role and inv is not None:
            return inv.on_hand
        return inv.available if inv is not None else 0

    def get_reserved(self, obj: Product) -> int:
        request = self.context.get("request")
        inv = getattr(obj, "inventory", None)
        if request and request.user.is_authenticated and request.user.is_admin_role and inv is not None:
            return inv.reserved
        return 0

    def get_available_stock(self, obj: Product) -> int:
        inv = getattr(obj, "inventory", None)
        return inv.available if inv is not None else 0

    def get_in_stock(self, obj: Product) -> bool:
        return self.get_available_stock(obj) > 0

    def validate_sku(self, value: str) -> str:
        normalized = value.strip().upper()
        qs = Product.objects.filter(sku=normalized)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("A product with this SKU already exists.")
        return normalized

    def validate_price(self, value: Decimal) -> Decimal:
        if value < Decimal("0.00"):
            raise serializers.ValidationError("Price must be non-negative.")
        return value

    def create(self, validated_data: dict) -> Product:
        from apps.inventory.services import adjust_stock

        initial_stock = validated_data.pop("initial_stock", 0)
        product = super().create(validated_data)
        if initial_stock > 0:
            request = self.context.get("request")
            actor = request.user if request and request.user.is_authenticated else None
            adjust_stock(
                product_id=product.id,
                quantity_delta=initial_stock,
                reason="Initial product stock",
                actor=actor,
            )
            product.refresh_from_db()
        return product
