"""
Database-backed Admin Dashboard & Analytics Query Services.

Uses Django ORM aggregations (`Sum`, `Count`, `Max`, `TruncDate`, `TruncMonth`) backed
by composite PostgreSQL indexes (`idx_order_status_created`, `idx_order_cust_created`,
`idx_order_item_prod_order`, `idx_order_item_cat_name`, `idx_inv_onhand_reserved`).
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any, Iterator

from django.db.models import Count, DecimalField, F, Max, Q, Sum, Value
from django.db.models.functions import Coalesce, TruncDate, TruncMonth
from django.utils import timezone

from apps.accounts.models import User, UserRole
from apps.catalog.models import Product
from apps.inventory.models import Inventory
from apps.orders.models import Order, OrderItem, OrderStatus
from apps.payments.models import Payment

REVENUE_ORDER_STATUSES = [
    OrderStatus.CONFIRMED,
    OrderStatus.PROCESSING,
    OrderStatus.SHIPPED,
    OrderStatus.DELIVERED,
]


def get_dashboard_summary() -> dict[str, Any]:
    """Compute real-time database-backed KPIs, low-stock alerts, and recent activity."""
    total_customers = User.objects.filter(role=UserRole.CUSTOMER).count()
    active_products = Product.objects.filter(is_active=True).count()

    order_aggs = Order.objects.aggregate(
        total_orders=Count("id"),
        pending_orders=Count("id", filter=Q(status=OrderStatus.PENDING)),
        cancelled_orders=Count("id", filter=Q(status=OrderStatus.CANCELLED)),
        revenue=Coalesce(
            Sum("total_amount", filter=Q(status__in=REVENUE_ORDER_STATUSES)),
            Value(Decimal("0.00")),
            output_field=DecimalField(max_digits=14, decimal_places=2),
        ),
    )

    low_stock_qs = (
        Inventory.objects.select_related("product", "product__category")
        .filter(product__is_active=True)
        .annotate(available_calc=F("on_hand") - F("reserved"))
        .filter(available_calc__lte=F("low_stock_threshold"))
        .order_by("available_calc", "product__name")
    )
    low_stock_count = low_stock_qs.count()
    low_stock_products = [
        {
            "product_id": inv.product_id,
            "sku": inv.product.sku,
            "name": inv.product.name,
            "category": inv.product.category.name,
            "on_hand": inv.on_hand,
            "reserved": inv.reserved,
            "available": inv.available,
            "low_stock_threshold": inv.low_stock_threshold,
        }
        for inv in low_stock_qs[:10]
    ]

    recent_orders = [
        {
            "id": o.id,
            "order_number": o.order_number,
            "customer_email": o.customer.email,
            "customer_name": o.customer.full_name,
            "status": o.status,
            "total_amount": str(o.total_amount),
            "created_at": o.created_at.isoformat(),
        }
        for o in Order.objects.select_related("customer").order_by("-created_at")[:10]
    ]

    recent_payments = [
        {
            "id": p.id,
            "transaction_reference": p.transaction_reference,
            "order_number": p.order.order_number,
            "customer_email": p.order.customer.email,
            "amount": str(p.amount),
            "status": p.status,
            "created_at": p.created_at.isoformat(),
        }
        for p in Payment.objects.select_related("order", "order__customer").order_by("-created_at")[:10]
    ]

    return {
        "totals": {
            "customers": total_customers,
            "active_products": active_products,
            "orders": order_aggs["total_orders"],
            "revenue": str(order_aggs["revenue"]),
            "pending_orders": order_aggs["pending_orders"],
            "cancelled_orders": order_aggs["cancelled_orders"],
            "low_stock_products": low_stock_count,
        },
        "low_stock_products": low_stock_products,
        "recent_orders": recent_orders,
        "recent_payments": recent_payments,
    }


def get_sales_analytics(days: int = 30) -> dict[str, Any]:
    """
    Aggregated sales reports:
    - daily_sales (last N days)
    - monthly_revenue
    - best_selling_products
    - top_categories
    - order_status_distribution
    """
    since = timezone.now() - timedelta(days=max(1, min(days, 365)))
    paid_orders = Order.objects.filter(status__in=REVENUE_ORDER_STATUSES)

    daily_rows = (
        paid_orders.filter(created_at__gte=since)
        .annotate(day=TruncDate("created_at"))
        .values("day")
        .annotate(
            orders_count=Count("id"),
            revenue=Coalesce(
                Sum("total_amount"),
                Value(Decimal("0.00")),
                output_field=DecimalField(max_digits=14, decimal_places=2),
            ),
        )
        .order_by("day")
    )
    daily_sales = [
        {
            "date": row["day"].isoformat() if row["day"] else None,
            "orders_count": row["orders_count"],
            "revenue": str(row["revenue"]),
        }
        for row in daily_rows
    ]

    monthly_rows = (
        paid_orders.annotate(month=TruncMonth("created_at"))
        .values("month")
        .annotate(
            orders_count=Count("id"),
            revenue=Coalesce(
                Sum("total_amount"),
                Value(Decimal("0.00")),
                output_field=DecimalField(max_digits=14, decimal_places=2),
            ),
        )
        .order_by("month")
    )
    monthly_revenue = [
        {
            "month": row["month"].strftime("%Y-%m") if row["month"] else None,
            "orders_count": row["orders_count"],
            "revenue": str(row["revenue"]),
        }
        for row in monthly_rows
    ]

    best_sellers_rows = (
        OrderItem.objects.filter(order__status__in=REVENUE_ORDER_STATUSES)
        .values("product_id", "product_sku", "product_name")
        .annotate(
            units_sold=Sum("quantity"),
            revenue=Coalesce(
                Sum("line_total"),
                Value(Decimal("0.00")),
                output_field=DecimalField(max_digits=14, decimal_places=2),
            ),
        )
        .order_by("-units_sold", "-revenue")[:10]
    )
    best_selling_products = [
        {
            "product_id": r["product_id"],
            "sku": r["product_sku"],
            "product_name": r["product_name"],
            "units_sold": r["units_sold"],
            "revenue": str(r["revenue"]),
        }
        for r in best_sellers_rows
    ]

    top_categories_rows = (
        OrderItem.objects.filter(order__status__in=REVENUE_ORDER_STATUSES)
        .values("category_name")
        .annotate(
            units_sold=Sum("quantity"),
            orders_count=Count("order_id", distinct=True),
            revenue=Coalesce(
                Sum("line_total"),
                Value(Decimal("0.00")),
                output_field=DecimalField(max_digits=14, decimal_places=2),
            ),
        )
        .order_by("-revenue")[:10]
    )
    top_categories = [
        {
            "category": r["category_name"] or "Uncategorized",
            "units_sold": r["units_sold"],
            "orders_count": r["orders_count"],
            "revenue": str(r["revenue"]),
        }
        for r in top_categories_rows
    ]

    status_rows = (
        Order.objects.values("status")
        .annotate(
            count=Count("id"),
            total_value=Coalesce(
                Sum("total_amount"),
                Value(Decimal("0.00")),
                output_field=DecimalField(max_digits=14, decimal_places=2),
            ),
        )
        .order_by("-count")
    )
    order_status_distribution = [
        {
            "status": r["status"],
            "count": r["count"],
            "total_value": str(r["total_value"]),
        }
        for r in status_rows
    ]

    return {
        "period_days": days,
        "daily_sales": daily_sales,
        "monthly_revenue": monthly_revenue,
        "best_selling_products": best_selling_products,
        "top_categories": top_categories,
        "order_status_distribution": order_status_distribution,
    }


def get_customer_purchase_summary(limit: int = 50) -> list[dict[str, Any]]:
    """Aggregated customer purchase history (orders count, total spent, last order date)."""
    rows = (
        User.objects.filter(role=UserRole.CUSTOMER)
        .annotate(
            orders_count=Count("orders", distinct=True),
            total_spent=Coalesce(
                Sum("orders__total_amount", filter=Q(orders__status__in=REVENUE_ORDER_STATUSES)),
                Value(Decimal("0.00")),
                output_field=DecimalField(max_digits=14, decimal_places=2),
            ),
            last_order_at=Max("orders__created_at"),
        )
        .order_by("-total_spent", "-orders_count")[:limit]
    )
    return [
        {
            "customer_id": u.id,
            "email": u.email,
            "full_name": u.full_name,
            "is_active": u.is_active,
            "orders_count": u.orders_count,
            "total_spent": str(u.total_spent),
            "last_order_at": u.last_order_at.isoformat() if u.last_order_at else None,
        }
        for u in rows
    ]


def iter_order_report_rows(
    *,
    status_filter: str = "",
    search: str = "",
    date_from: str = "",
    date_to: str = "",
) -> Iterator[list[Any]]:
    """
    Lazy generator yielding filtered order rows for memory-efficient CSV streaming.
    """
    qs = Order.objects.select_related("customer").order_by("-created_at")
    if status_filter:
        qs = qs.filter(status=status_filter)
    if search:
        qs = qs.filter(
            Q(order_number__icontains=search)
            | Q(customer__email__icontains=search)
            | Q(customer__full_name__icontains=search)
        )
    if date_from:
        qs = qs.filter(created_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(created_at__date__lte=date_to)

    for order in qs.iterator(chunk_size=500):
        yield [
            order.order_number,
            order.created_at.strftime("%Y-%m-%d %H:%M:%S UTC"),
            order.customer.email,
            order.customer.full_name,
            order.status,
            order.coupon_code or "",
            f"{order.subtotal:.2f}",
            f"{order.discount_amount:.2f}",
            f"{order.tax_amount:.2f}",
            f"{order.shipping_amount:.2f}",
            f"{order.total_amount:.2f}",
        ]
