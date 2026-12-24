"""Django-filter classes for product search, category hierarchy, price range, and stock."""

from __future__ import annotations

import django_filters
from django.db.models import F, QuerySet

from apps.catalog.models import Category, Product


class ProductFilter(django_filters.FilterSet):
    category = django_filters.CharFilter(method="filter_category")
    min_price = django_filters.NumberFilter(field_name="price", lookup_expr="gte")
    max_price = django_filters.NumberFilter(field_name="price", lookup_expr="lte")
    in_stock = django_filters.BooleanFilter(method="filter_in_stock")
    is_active = django_filters.BooleanFilter(field_name="is_active")

    class Meta:
        model = Product
        fields = ["category", "min_price", "max_price", "in_stock", "is_active"]

    def filter_category(self, queryset: QuerySet[Product], name: str, value: str) -> QuerySet[Product]:
        """Accept either numeric category ID or category slug, matching all subcategories too."""
        cat: Category | None
        if value.isdigit():
            cat = Category.objects.filter(id=int(value)).first()
        else:
            cat = Category.objects.filter(slug=value).first()
        if cat is None:
            return queryset.none()
        return queryset.filter(category_id__in=cat.get_descendant_ids())

    def filter_in_stock(self, queryset: QuerySet[Product], name: str, value: bool) -> QuerySet[Product]:
        if value:
            return queryset.filter(inventory__on_hand__gt=F("inventory__reserved"))
        return queryset.filter(inventory__on_hand__lte=F("inventory__reserved"))
