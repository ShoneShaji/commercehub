"""Admin Dashboard and Reports routes under /api/admin/."""

from django.urls import path

from apps.analytics.views import (
    AdminCustomerHistoryReportView,
    AdminDashboardView,
    AdminOrderReportCSVExportView,
    AdminReportsView,
)

urlpatterns = [
    path("dashboard/", AdminDashboardView.as_view(), name="admin-dashboard-api"),
    path("reports/", AdminReportsView.as_view(), name="admin-reports-api"),
    path("reports/customers/", AdminCustomerHistoryReportView.as_view(), name="admin-reports-customers-api"),
    path("reports/orders/export/", AdminOrderReportCSVExportView.as_view(), name="admin-reports-orders-csv"),
]
