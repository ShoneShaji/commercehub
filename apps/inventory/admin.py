from django.contrib import admin

from apps.inventory.models import Inventory, InventoryMovement, StockReservation


@admin.register(Inventory)
class InventoryAdmin(admin.ModelAdmin):
    list_display = ("product", "on_hand", "reserved", "available", "low_stock_threshold", "updated_at")
    search_fields = ("product__sku", "product__name")
    list_select_related = ("product",)


@admin.register(InventoryMovement)
class InventoryMovementAdmin(admin.ModelAdmin):
    list_display = (
        "inventory",
        "movement_type",
        "quantity_delta",
        "on_hand_before",
        "on_hand_after",
        "reserved_before",
        "reserved_after",
        "actor",
        "created_at",
    )
    list_filter = ("movement_type", "created_at")
    search_fields = ("inventory__product__sku", "reason", "reference_id")
    readonly_fields = (
        "inventory",
        "actor",
        "movement_type",
        "quantity_delta",
        "on_hand_before",
        "on_hand_after",
        "reserved_before",
        "reserved_after",
        "reason",
        "reference_type",
        "reference_id",
        "created_at",
    )


@admin.register(StockReservation)
class StockReservationAdmin(admin.ModelAdmin):
    list_display = ("order", "inventory", "quantity", "status", "expires_at", "released_at")
    list_filter = ("status",)
    list_select_related = ("order", "inventory__product")
