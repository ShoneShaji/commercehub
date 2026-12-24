"""Routes under /api/admin/inventory/."""

from django.urls import path

from apps.inventory.views import (
    AdminInventoryListView,
    AdminInventoryMovementListView,
    AdminLowStockListView,
    AdminReleaseExpiredReservationsView,
    AdminStockAdjustView,
)

urlpatterns = [
    path("", AdminInventoryListView.as_view(), name="admin-inventory-list"),
    path("adjust/", AdminStockAdjustView.as_view(), name="admin-inventory-adjust"),
    path("low-stock/", AdminLowStockListView.as_view(), name="admin-inventory-low-stock"),
    path("movements/", AdminInventoryMovementListView.as_view(), name="admin-inventory-movements"),
    path(
        "release-expired/",
        AdminReleaseExpiredReservationsView.as_view(),
        name="admin-inventory-release-expired",
    ),
]
