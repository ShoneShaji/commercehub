from django.contrib import admin

from apps.payments.models import Payment, Refund, WebhookEvent


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ("transaction_reference", "order", "amount", "currency", "status", "provider", "created_at")
    list_filter = ("status", "provider")
    search_fields = ("transaction_reference", "order__order_number")
    list_select_related = ("order",)


@admin.register(Refund)
class RefundAdmin(admin.ModelAdmin):
    list_display = ("refund_reference", "payment", "order", "amount", "status", "initiated_by", "created_at")
    list_filter = ("status",)
    search_fields = ("refund_reference", "payment__transaction_reference", "order__order_number")


@admin.register(WebhookEvent)
class WebhookEventAdmin(admin.ModelAdmin):
    list_display = ("event_id", "event_type", "payment", "signature_verified", "processed", "created_at")
    list_filter = ("event_type", "signature_verified", "processed")
    search_fields = ("event_id", "payment__transaction_reference")
