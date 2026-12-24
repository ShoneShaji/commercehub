"""Product and hierarchical Category models with strict DB constraints and indexes."""

from __future__ import annotations

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import CheckConstraint, Q
from django.utils.text import slugify

from apps.common.models import TimestampedModel


class Category(TimestampedModel):
    """Hierarchical product category supporting categories and subcategories."""

    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=140, unique=True, db_index=True)
    description = models.TextField(blank=True)
    parent = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="subcategories",
    )
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        verbose_name_plural = "categories"
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["parent", "name"],
                name="uq_category_parent_name",
            ),
        ]
        indexes = [
            models.Index(fields=["parent", "is_active"], name="idx_cat_parent_active"),
        ]

    def __str__(self) -> str:
        return self.full_path

    @property
    def full_path(self) -> str:
        parts = [self.name]
        current = self.parent
        seen: set[int] = {self.pk} if self.pk else set()
        while current is not None and current.pk not in seen:
            seen.add(current.pk)
            parts.append(current.name)
            current = current.parent
        return " / ".join(reversed(parts))

    def clean(self) -> None:
        super().clean()
        if self.parent_id is not None:
            if self.pk and self.parent_id == self.pk:
                raise ValidationError({"parent": "A category cannot be its own parent."})
            # Prevent cycles in category hierarchy
            ancestor = self.parent
            visited: set[int] = {self.pk} if self.pk else set()
            while ancestor is not None:
                if ancestor.pk in visited:
                    raise ValidationError({"parent": "Circular category hierarchy detected."})
                visited.add(ancestor.pk)
                ancestor = ancestor.parent

    def save(self, *args, **kwargs) -> None:
        if not self.slug:
            base_slug = slugify(self.name) or "category"
            slug = base_slug
            counter = 1
            while Category.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                slug = f"{base_slug}-{counter}"
                counter += 1
            self.slug = slug
        self.full_clean()
        super().save(*args, **kwargs)

    def get_descendant_ids(self) -> list[int]:
        """Return this category ID and all recursive subcategory IDs (BFS, cycle-safe)."""
        ids: list[int] = [self.id]
        frontier: list[int] = [self.id]
        seen: set[int] = {self.id}
        while frontier:
            children = list(
                Category.objects.filter(parent_id__in=frontier).values_list("id", flat=True)
            )
            frontier = [cid for cid in children if cid not in seen]
            seen.update(frontier)
            ids.extend(frontier)
        return ids


class Product(TimestampedModel):
    """
    Catalog product. Deactivation (`is_active=False`) is preferred over deletion,
    and historical OrderItems store immutable snapshots so history is never destroyed.
    """

    name = models.CharField(max_length=200, db_index=True)
    slug = models.SlugField(max_length=220, unique=True, db_index=True)
    sku = models.CharField(max_length=64, unique=True, db_index=True)
    category = models.ForeignKey(
        Category,
        on_delete=models.PROTECT,
        related_name="products",
    )
    description = models.TextField(blank=True)
    price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    image = models.ImageField(upload_to="products/", blank=True, null=True)
    image_url = models.URLField(max_length=500, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            CheckConstraint(
                condition=Q(price__gte=Decimal("0.00")),
                name="chk_product_price_non_negative",
            ),
        ]
        indexes = [
            models.Index(fields=["is_active", "category", "price"], name="idx_prod_active_cat_price"),
            models.Index(fields=["is_active", "-created_at"], name="idx_prod_active_created"),
            models.Index(fields=["price"], name="idx_prod_price"),
        ]

    def __str__(self) -> str:
        return f"{self.sku} - {self.name}"

    @property
    def display_image_url(self) -> str:
        if self.image:
            try:
                return self.image.url
            except ValueError:
                pass
        return self.image_url

    def clean(self) -> None:
        super().clean()
        if self.sku:
            self.sku = self.sku.strip().upper()
        if self.price is not None and self.price < Decimal("0.00"):
            raise ValidationError({"price": "Product price cannot be negative."})

    def save(self, *args, **kwargs) -> None:
        if self.sku:
            self.sku = self.sku.strip().upper()
        if not self.slug:
            base_slug = slugify(f"{self.name}-{self.sku}")[:210] or "product"
            slug = base_slug
            counter = 1
            while Product.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                slug = f"{base_slug}-{counter}"
                counter += 1
            self.slug = slug
        self.full_clean()
        super().save(*args, **kwargs)
