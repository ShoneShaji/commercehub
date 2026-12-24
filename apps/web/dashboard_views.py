"""Admin Dashboard web views backed by live PostgreSQL aggregations and domain services."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import F, Q
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from apps.accounts.models import User, UserRole
from apps.analytics.services import (
    get_customer_purchase_summary,
    get_dashboard_summary,
    get_sales_analytics,
)
from apps.cart.models import Coupon, DiscountType
from apps.catalog.models import Category, Product
from apps.common.exceptions import CommerceHubError
from apps.inventory.models import Inventory, InventoryMovement
from apps.inventory.services import adjust_stock, release_expired_reservations
from apps.orders.models import Order, OrderStatus
from apps.orders.services import ALLOWED_ADMIN_TRANSITIONS, transition_order_status
from apps.payments.models import Payment
from apps.payments.services import create_refund
from apps.web.decorators import admin_required


@admin_required
def dashboard_home(request: HttpRequest) -> HttpResponse:
    summary = get_dashboard_summary()
    analytics = get_sales_analytics(days=30)
    return render(
        request,
        "dashboard/home.html",
        {
            "summary": summary,
            "analytics": analytics,
            "active_nav": "overview",
        },
    )


@admin_required
def dashboard_products(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "create_category":
                parent_id = request.POST.get("parent_id", "").strip()
                Category.objects.create(
                    name=request.POST.get("name", "").strip(),
                    description=request.POST.get("description", "").strip(),
                    parent_id=int(parent_id) if parent_id.isdigit() else None,
                )
                messages.success(request, "Category created.")
            elif action == "create_product":
                price = Decimal(request.POST.get("price", "0"))
                initial_stock = int(request.POST.get("initial_stock", "0") or 0)
                product = Product.objects.create(
                    name=request.POST.get("name", "").strip(),
                    sku=request.POST.get("sku", "").strip().upper(),
                    category_id=int(request.POST["category_id"]),
                    price=price,
                    description=request.POST.get("description", "").strip(),
                    image_url=request.POST.get("image_url", "").strip(),
                    image=request.FILES.get("image"),
                )
                if initial_stock > 0:
                    adjust_stock(
                        product_id=product.id,
                        quantity_delta=initial_stock,
                        reason="Initial stock at product creation",
                        actor=request.user,
                    )
                messages.success(request, f"Product {product.sku} created.")
            elif action == "update_product":
                product = get_object_or_404(Product, id=request.POST.get("product_id"))
                product.name = request.POST.get("name", product.name).strip()
                product.price = Decimal(request.POST.get("price", str(product.price)))
                product.description = request.POST.get("description", product.description).strip()
                product.category_id = int(request.POST.get("category_id", product.category_id))
                if request.FILES.get("image"):
                    product.image = request.FILES["image"]
                elif request.POST.get("image_url", "").strip():
                    product.image_url = request.POST.get("image_url", "").strip()
                product.save()
                messages.success(request, f"Product {product.sku} updated.")
            elif action == "toggle_product":
                product = get_object_or_404(Product, id=request.POST.get("product_id"))
                product.is_active = not product.is_active
                product.save(update_fields=["is_active", "updated_at"])
                state = "activated" if product.is_active else "deactivated"
                messages.info(request, f"Product {product.sku} {state} (historical orders preserved).")
        except Exception as exc:
            messages.error(request, f"Action failed: {exc}")
        return redirect("web:dashboard_products")

    q = request.GET.get("q", "").strip()
    qs = Product.objects.select_related("category", "inventory").order_by("-created_at")
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(sku__icontains=q) | Q(category__name__icontains=q))
    paginator = Paginator(qs, 15)
    page_obj = paginator.get_page(request.GET.get("page"))
    categories = Category.objects.select_related("parent").order_by("name")
    return render(
        request,
        "dashboard/products.html",
        {
            "page_obj": page_obj,
            "categories": categories,
            "q": q,
            "active_nav": "products",
        },
    )


@admin_required
def dashboard_inventory(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "adjust":
                product_id = int(request.POST["product_id"])
                delta = int(request.POST.get("quantity_delta", "0") or 0)
                reason = request.POST.get("reason", "").strip()
                raw_threshold = request.POST.get("low_stock_threshold", "").strip()
                threshold = int(raw_threshold) if raw_threshold.isdigit() else None
                adjust_stock(
                    product_id=product_id,
                    quantity_delta=delta,
                    reason=reason,
                    actor=request.user,
                    low_stock_threshold=threshold,
                )
                messages.success(request, "Inventory updated and audit movement recorded.")
            elif action == "release_expired":
                count = release_expired_reservations()
                messages.info(request, f"Released {count} expired stock reservation(s).")
        except (CommerceHubError, ValueError) as exc:
            messages.error(request, getattr(exc, "message", str(exc)))
        return redirect("web:dashboard_inventory")

    low_only = request.GET.get("low_stock") == "1"
    inv_qs = Inventory.objects.select_related("product", "product__category").order_by("product__name")
    if low_only:
        inv_qs = inv_qs.annotate(avail=F("on_hand") - F("reserved")).filter(avail__lte=F("low_stock_threshold"))

    movements = InventoryMovement.objects.select_related("inventory__product", "actor")[:30]
    return render(
        request,
        "dashboard/inventory.html",
        {
            "inventories": inv_qs,
            "movements": movements,
            "low_only": low_only,
            "active_nav": "inventory",
        },
    )


@admin_required
def dashboard_orders(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        order_id = int(request.POST["order_id"])
        new_status = request.POST.get("status", "")
        reason = request.POST.get("reason", "").strip()
        try:
            order = transition_order_status(
                order_id=order_id,
                new_status=new_status,
                actor=request.user,
                reason=reason,
            )
            messages.success(request, f"Order {order.order_number} transitioned to {order.status}.")
        except CommerceHubError as exc:
            messages.error(request, exc.message)
        return redirect("web:dashboard_orders")

    status_filter = request.GET.get("status", "").strip()
    q = request.GET.get("q", "").strip()
    qs = Order.objects.select_related("customer").prefetch_related("items", "status_history").order_by("-created_at")
    if status_filter:
        qs = qs.filter(status=status_filter)
    if q:
        qs = qs.filter(
            Q(order_number__icontains=q)
            | Q(customer__email__icontains=q)
            | Q(customer__full_name__icontains=q)
        )

    paginator = Paginator(qs, 15)
    page_obj = paginator.get_page(request.GET.get("page"))

    orders_with_transitions = [
        (order, sorted(ALLOWED_ADMIN_TRANSITIONS.get(order.status, set())))
        for order in page_obj.object_list
    ]
    return render(
        request,
        "dashboard/orders.html",
        {
            "page_obj": page_obj,
            "orders_with_transitions": orders_with_transitions,
            "status_choices": OrderStatus.choices,
            "status_filter": status_filter,
            "q": q,
            "active_nav": "orders",
        },
    )


@admin_required
def dashboard_coupons(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "create":
                valid_from = timezone.make_aware(datetime.fromisoformat(request.POST["valid_from"]))
                valid_until = timezone.make_aware(datetime.fromisoformat(request.POST["valid_until"]))
                raw_limit = request.POST.get("usage_limit", "").strip()
                raw_max = request.POST.get("max_discount_amount", "").strip()
                Coupon.objects.create(
                    code=request.POST["code"].strip().upper(),
                    description=request.POST.get("description", "").strip(),
                    discount_type=request.POST.get("discount_type", DiscountType.PERCENTAGE),
                    discount_value=Decimal(request.POST["discount_value"]),
                    min_order_value=Decimal(request.POST.get("min_order_value", "0") or "0"),
                    max_discount_amount=Decimal(raw_max) if raw_max else None,
                    valid_from=valid_from,
                    valid_until=valid_until,
                    usage_limit=int(raw_limit) if raw_limit.isdigit() else None,
                )
                messages.success(request, "Coupon created.")
            elif action == "toggle":
                coupon = get_object_or_404(Coupon, id=request.POST["coupon_id"])
                coupon.is_active = not coupon.is_active
                coupon.save(update_fields=["is_active", "updated_at"])
                messages.info(request, f"Coupon {coupon.code} updated.")
        except Exception as exc:
            messages.error(request, f"Coupon error: {exc}")
        return redirect("web:dashboard_coupons")

    coupons = Coupon.objects.all()
    return render(
        request,
        "dashboard/coupons.html",
        {"coupons": coupons, "discount_types": DiscountType.choices, "active_nav": "coupons"},
    )


@admin_required
def dashboard_payments(request: HttpRequest) -> HttpResponse:
    if request.method == "POST" and request.POST.get("action") == "refund":
        payment_id = int(request.POST["payment_id"])
        raw_amount = request.POST.get("amount", "").strip()
        reason = request.POST.get("reason", "").strip()
        try:
            amount = Decimal(raw_amount) if raw_amount else None
            refund = create_refund(
                payment_id=payment_id,
                amount=amount,
                reason=reason,
                actor=request.user,
            )
            messages.success(request, f"Refund {refund.refund_reference} (${refund.amount:.2f}) issued.")
        except (CommerceHubError, InvalidOperation) as exc:
            messages.error(request, getattr(exc, "message", str(exc)))
        return redirect("web:dashboard_payments")

    payments = (
        Payment.objects.select_related("order", "order__customer")
        .prefetch_related("refunds", "webhook_events")
        .order_by("-created_at")[:50]
    )
    return render(
        request,
        "dashboard/payments.html",
        {"payments": payments, "active_nav": "payments"},
    )


@admin_required
def dashboard_customers(request: HttpRequest) -> HttpResponse:
    if request.method == "POST" and request.POST.get("action") == "toggle_active":
        target = get_object_or_404(User, id=request.POST["user_id"])
        if target.pk == request.user.pk:
            messages.error(request, "Cannot deactivate your own account.")
        elif target.is_super_admin and not request.user.is_super_admin:
            messages.error(request, "Only Super Admins can modify Super Admin accounts.")
        else:
            target.is_active = not target.is_active
            target.save(update_fields=["is_active", "updated_at"])
            messages.info(request, f"Account {target.email} {'activated' if target.is_active else 'deactivated'}.")
        return redirect("web:dashboard_customers")

    customer_stats = get_customer_purchase_summary(limit=100)
    admins = User.objects.filter(role__in=[UserRole.ADMIN, UserRole.SUPER_ADMIN]).order_by("role", "email")
    return render(
        request,
        "dashboard/customers.html",
        {"customer_stats": customer_stats, "admins": admins, "active_nav": "customers"},
    )
