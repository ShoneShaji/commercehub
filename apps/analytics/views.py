"""Admin Dashboard, Sales Analytics, Customer Purchase History, and Streaming CSV Export views."""

from __future__ import annotations

from django.http import StreamingHttpResponse
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import IsAdminOrSuperAdmin
from apps.analytics.services import (
    get_customer_purchase_summary,
    get_dashboard_summary,
    get_sales_analytics,
    iter_order_report_rows,
)
from apps.common.utils import stream_csv_rows


@extend_schema(tags=["Admin Dashboard & Reports"])
class AdminDashboardView(APIView):
    """Real database-backed admin KPIs, low-stock alerts, and recent orders/payments."""

    permission_classes = [IsAdminOrSuperAdmin]

    @extend_schema(responses={200: dict})
    def get(self, request: Request) -> Response:
        return Response(get_dashboard_summary())


@extend_schema(tags=["Admin Dashboard & Reports"])
class AdminReportsView(APIView):
    """Daily sales, monthly revenue, best-selling products, top categories, and status distribution."""

    permission_classes = [IsAdminOrSuperAdmin]

    @extend_schema(
        parameters=[
            OpenApiParameter(name="days", type=int, required=False, description="Lookback window in days (default 30).")
        ],
        responses={200: dict},
    )
    def get(self, request: Request) -> Response:
        raw_days = request.query_params.get("days", "30")
        days = int(raw_days) if raw_days.isdigit() else 30
        data = get_sales_analytics(days=days)
        data["customer_purchase_history"] = get_customer_purchase_summary(limit=25)
        return Response(data)


@extend_schema(tags=["Admin Dashboard & Reports"])
class AdminCustomerHistoryReportView(APIView):
    """Customer lifetime spend and purchase counts."""

    permission_classes = [IsAdminOrSuperAdmin]

    @extend_schema(responses={200: dict})
    def get(self, request: Request) -> Response:
        return Response({"customers": get_customer_purchase_summary(limit=100)})


@extend_schema(tags=["Admin Dashboard & Reports"])
class AdminOrderReportCSVExportView(APIView):
    """Streaming CSV export of filtered order reports (constant memory usage)."""

    permission_classes = [IsAdminOrSuperAdmin]

    @extend_schema(
        parameters=[
            OpenApiParameter(name="status", type=str, required=False),
            OpenApiParameter(name="search", type=str, required=False),
            OpenApiParameter(name="date_from", type=str, required=False, description="YYYY-MM-DD"),
            OpenApiParameter(name="date_to", type=str, required=False, description="YYYY-MM-DD"),
        ],
        responses={200: str},
    )
    def get(self, request: Request) -> StreamingHttpResponse:
        headers = [
            "Order Number",
            "Created At",
            "Customer Email",
            "Customer Name",
            "Status",
            "Coupon Code",
            "Subtotal",
            "Discount",
            "Tax",
            "Shipping",
            "Total Amount",
        ]
        rows = iter_order_report_rows(
            status_filter=request.query_params.get("status", "").strip(),
            search=request.query_params.get("search", "").strip(),
            date_from=request.query_params.get("date_from", "").strip(),
            date_to=request.query_params.get("date_to", "").strip(),
        )
        response = StreamingHttpResponse(
            stream_csv_rows(headers, rows),
            content_type="text/csv",
        )
        response["Content-Disposition"] = 'attachment; filename="commercehub-orders-report.csv"'
        return response
