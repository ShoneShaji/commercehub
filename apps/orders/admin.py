from django.contrib import admin

from apps.orders.models import Order, OrderItem, OrderStatusHistory


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    readonly_fields = ("product", "product_sku", "product_name", "unit_price", "quantity", "line_total")


class OrderStatusHistoryInline(admin.TabularInline):
    model = OrderStatusHistory
    extra = 0
    readonly_fields = ("from_status", "to_status", "changed_by", "reason", "created_at")


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("order_number", "customer", "status", "total_amount", "coupon_code", "created_at")
    list_filter = ("status", "created_at")
    search_fields = ("order_number", "customer__email")
    list_select_related = ("customer",)
    inlines = [OrderItemInline, OrderStatusHistoryInline]
