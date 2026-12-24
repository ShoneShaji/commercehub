"""Signals ensuring every newly created Product automatically gets an Inventory record."""

from __future__ import annotations

from typing import Any

from django.db.models.signals import post_save
from django.dispatch import receiver

from apps.catalog.models import Product
from apps.inventory.models import Inventory


@receiver(post_save, sender=Product)
def ensure_inventory_exists(sender: type[Product], instance: Product, created: bool, **kwargs: Any) -> None:
    if created:
        Inventory.objects.get_or_create(product=instance)
