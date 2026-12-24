"""Customer-facing storefront views backed directly by CommerceHub domain services."""

from __future__ import annotations

import uuid

from django.contrib import messages
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import F, Q
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render

from apps.accounts.models import Address, User, UserRole
from apps.cart.services import (
    add_to_cart,
    apply_coupon_to_cart,
    calculate_cart_summary,
    get_or_create_cart,
    remove_cart_item,
    remove_coupon_from_cart,
    update_cart_item,
)
from apps.catalog.models import Category, Product
from apps.common.exceptions import CommerceHubError
from apps.orders.models import Order, OrderStatus
from apps.orders.services import CUSTOMER_CANCELLABLE_STATUSES, cancel_order, checkout_cart
from apps.payments.models import Payment
from apps.payments.services import initiate_payment, simulate_gateway_callback


def home(request: HttpRequest) -> HttpResponse:
    """Storefront catalog with search, category tree filtering, price range, sorting, and pagination."""
    qs = Product.objects.select_related("category", "inventory").filter(
        is_active=True,
        category__is_active=True,
    )

    q = request.GET.get("q", "").strip()
    category_slug = request.GET.get("category", "").strip()
    min_price = request.GET.get("min_price", "").strip()
    max_price = request.GET.get("max_price", "").strip()
    in_stock = request.GET.get("in_stock", "").strip()
    sort = request.GET.get("sort", "-created_at").strip()

    if q:
        qs = qs.filter(
            Q(name__icontains=q)
            | Q(sku__icontains=q)
            | Q(description__icontains=q)
            | Q(category__name__icontains=q)
        )
    if category_slug:
        cat = Category.objects.filter(slug=category_slug, is_active=True).first()
        if cat:
            qs = qs.filter(category_id__in=cat.get_descendant_ids())
    if min_price:
        try:
            qs = qs.filter(price__gte=min_price)
        except ValueError:
            pass
    if max_price:
        try:
            qs = qs.filter(price__lte=max_price)
        except ValueError:
            pass
    if in_stock == "1":
        qs = qs.filter(inventory__on_hand__gt=F("inventory__reserved"))

    sort_map = {
        "-created_at": "-created_at",
        "price": "price",
        "-price": "-price",
        "name": "name",
    }
    qs = qs.order_by(sort_map.get(sort, "-created_at"))

    paginator = Paginator(qs, 12)
    page_obj = paginator.get_page(request.GET.get("page"))

    categories = Category.objects.filter(is_active=True).select_related("parent").order_by("name")
    return render(
        request,
        "web/catalog.html",
        {
            "page_obj": page_obj,
            "categories": categories,
            "filters": {
                "q": q,
                "category": category_slug,
                "min_price": min_price,
                "max_price": max_price,
                "in_stock": in_stock,
                "sort": sort,
            },
        },
    )


def product_detail(request: HttpRequest, slug: str) -> HttpResponse:
    product = get_object_or_404(
        Product.objects.select_related("category", "inventory"),
        slug=slug,
        is_active=True,
    )
    related = (
        Product.objects.select_related("category", "inventory")
        .filter(category=product.category, is_active=True)
        .exclude(pk=product.pk)[:4]
    )
    return render(request, "web/product_detail.html", {"product": product, "related_products": related})


def register_view(request: HttpRequest) -> HttpResponse:
    if request.user.is_authenticated:
        return redirect("web:home")
    if request.method == "POST":
        email = request.POST.get("email", "").strip().lower()
        full_name = request.POST.get("full_name", "").strip()
        phone = request.POST.get("phone", "").strip()
        password = request.POST.get("password", "")
        password_confirm = request.POST.get("password_confirm", "")

        if not email or not full_name or len(password) < 8:
            messages.error(request, "Provide a valid email, full name, and a password of at least 8 characters.")
        elif password != password_confirm:
            messages.error(request, "Passwords do not match.")
        elif User.objects.filter(email=email).exists():
            messages.error(request, "An account with this email already exists.")
        else:
            user = User.objects.create_user(
                email=email,
                full_name=full_name,
                phone=phone,
                password=password,
                role=UserRole.CUSTOMER,
            )
            login(request, user)
            messages.success(request, "Welcome to CommerceHub! Your account has been created.")
            return redirect("web:home")
    return render(request, "web/register.html")


def login_view(request: HttpRequest) -> HttpResponse:
    if request.user.is_authenticated:
        return redirect("web:dashboard_home" if request.user.is_admin_role else "web:home")
    if request.method == "POST":
        email = request.POST.get("email", "").strip().lower()
        password = request.POST.get("password", "")
        existing = User.objects.filter(email=email).first()
        if existing and not existing.is_active:
            messages.error(request, "This account has been deactivated.")
        else:
            user = authenticate(request, username=email, password=password)
            if user is not None:
                login(request, user)
                next_url = request.GET.get("next") or request.POST.get("next")
                if next_url:
                    return redirect(next_url)
                return redirect("web:dashboard_home" if user.is_admin_role else "web:home")
            messages.error(request, "Invalid email or password.")
    return render(request, "web/login.html", {"next": request.GET.get("next", "")})


@login_required
def logout_view(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        logout(request)
        messages.info(request, "You have been logged out.")
    return redirect("web:home")


@login_required
def account_view(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "update_profile":
            request.user.full_name = request.POST.get("full_name", request.user.full_name).strip()
            request.user.phone = request.POST.get("phone", "").strip()
            request.user.save(update_fields=["full_name", "phone", "updated_at"])
            messages.success(request, "Profile updated.")
        elif action == "change_password":
            current = request.POST.get("current_password", "")
            new_pw = request.POST.get("new_password", "")
            confirm = request.POST.get("new_password_confirm", "")
            if not request.user.check_password(current):
                messages.error(request, "Current password is incorrect.")
            elif len(new_pw) < 8 or new_pw != confirm:
                messages.error(request, "New passwords must match and be at least 8 characters.")
            else:
                request.user.set_password(new_pw)
                request.user.save(update_fields=["password", "updated_at"])
                update_session_auth_hash(request, request.user)
                messages.success(request, "Password changed successfully.")
        elif action == "add_address":
            is_default = request.POST.get("is_default") == "on"
            if is_default:
                Address.objects.filter(user=request.user, is_default=True).update(is_default=False)
            Address.objects.create(
                user=request.user,
                label=request.POST.get("label", "Home").strip() or "Home",
                recipient_name=request.POST.get("recipient_name", request.user.full_name).strip(),
                phone=request.POST.get("phone", "").strip(),
                line1=request.POST.get("line1", "").strip(),
                line2=request.POST.get("line2", "").strip(),
                city=request.POST.get("city", "").strip(),
                state=request.POST.get("state", "").strip(),
                postal_code=request.POST.get("postal_code", "").strip(),
                country=request.POST.get("country", "US").strip() or "US",
                is_default=is_default,
            )
            messages.success(request, "Address saved.")
        elif action == "delete_address":
            addr_id = request.POST.get("address_id")
            Address.objects.filter(user=request.user, id=addr_id).delete()
            messages.info(request, "Address removed.")
        return redirect("web:account")

    addresses = Address.objects.filter(user=request.user)
    return render(request, "web/account.html", {"addresses": addresses})


@login_required
def cart_view(request: HttpRequest) -> HttpResponse:
    cart = get_or_create_cart(request.user)
    summary = calculate_cart_summary(cart)
    return render(request, "web/cart.html", {"cart_summary": summary})


@login_required
def cart_add(request: HttpRequest, product_id: int) -> HttpResponse:
    if request.method == "POST":
        raw_qty = request.POST.get("quantity", "1")
        qty = int(raw_qty) if raw_qty.isdigit() else 1
        try:
            add_to_cart(user=request.user, product_id=product_id, quantity=qty)
            messages.success(request, "Item added to your cart.")
        except CommerceHubError as exc:
            messages.error(request, exc.message)
    return redirect(request.POST.get("next") or "web:cart")


@login_required
def cart_update(request: HttpRequest, item_id: int) -> HttpResponse:
    if request.method == "POST":
        raw_qty = request.POST.get("quantity", "1")
        qty = int(raw_qty) if raw_qty.isdigit() else 0
        try:
            update_cart_item(user=request.user, item_id=item_id, quantity=qty)
            messages.success(request, "Cart updated.")
        except CommerceHubError as exc:
            messages.error(request, exc.message)
    return redirect("web:cart")


@login_required
def cart_remove(request: HttpRequest, item_id: int) -> HttpResponse:
    if request.method == "POST":
        try:
            remove_cart_item(user=request.user, item_id=item_id)
            messages.info(request, "Item removed from cart.")
        except CommerceHubError as exc:
            messages.error(request, exc.message)
    return redirect("web:cart")


@login_required
def cart_coupon(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        if request.POST.get("action") == "remove":
            remove_coupon_from_cart(user=request.user)
            messages.info(request, "Coupon removed.")
        else:
            code = request.POST.get("code", "")
            try:
                apply_coupon_to_cart(user=request.user, code=code)
                messages.success(request, f"Coupon '{code.strip().upper()}' applied!")
            except CommerceHubError as exc:
                messages.error(request, exc.message)
    return redirect("web:cart")


@login_required
def checkout_view(request: HttpRequest) -> HttpResponse:
    cart = get_or_create_cart(request.user)
    summary = calculate_cart_summary(cart)
    if summary.item_count == 0 and request.method == "GET":
        messages.info(request, "Your cart is empty.")
        return redirect("web:cart")

    addresses = list(Address.objects.filter(user=request.user))

    if request.method == "POST":
        idempotency_key = request.POST.get("idempotency_key", "").strip() or uuid.uuid4().hex
        selected_addr_id = request.POST.get("shipping_address_id", "").strip()
        shipping_address_id = int(selected_addr_id) if selected_addr_id.isdigit() else None

        inline_address = None
        if shipping_address_id is None:
            inline_address = {
                "label": "Checkout Address",
                "recipient_name": request.POST.get("recipient_name", ""),
                "phone": request.POST.get("phone", ""),
                "line1": request.POST.get("line1", ""),
                "line2": request.POST.get("line2", ""),
                "city": request.POST.get("city", ""),
                "state": request.POST.get("state", ""),
                "postal_code": request.POST.get("postal_code", ""),
                "country": request.POST.get("country", "US"),
            }

        try:
            order, created = checkout_cart(
                user=request.user,
                shipping_address_id=shipping_address_id,
                shipping_address=inline_address,
                coupon_code=request.POST.get("coupon_code", "").strip() or None,
                notes=request.POST.get("notes", ""),
                idempotency_key=idempotency_key,
            )
            payment, _ = initiate_payment(
                order_id=order.id,
                user=request.user,
                idempotency_key=f"init-{order.order_number}",
            )
            if created:
                messages.success(
                    request,
                    f"Order {order.order_number} placed and stock reserved! Complete payment below.",
                )
            else:
                messages.info(request, f"Duplicate checkout prevented — showing existing order {order.order_number}.")
            return redirect("web:payment_gateway", tx_ref=payment.transaction_reference)
        except CommerceHubError as exc:
            messages.error(request, exc.message)

    return render(
        request,
        "web/checkout.html",
        {
            "cart_summary": summary,
            "addresses": addresses,
            "idempotency_key": uuid.uuid4().hex,
        },
    )


@login_required
def payment_gateway_view(request: HttpRequest, tx_ref: str) -> HttpResponse:
    payment = get_object_or_404(
        Payment.objects.select_related("order", "order__customer").prefetch_related("order__items", "webhook_events"),
        transaction_reference=tx_ref,
    )
    if not request.user.is_admin_role and payment.order.customer_id != request.user.id:
        messages.error(request, "You do not have access to this payment.")
        return redirect("web:order_list")

    if request.method == "POST":
        outcome = request.POST.get("outcome", "")
        replay_event_id = request.POST.get("replay_event_id", "").strip() or None
        try:
            event, newly_processed = simulate_gateway_callback(
                payment=payment,
                outcome=outcome,
                event_id=replay_event_id,
            )
            if not newly_processed:
                messages.info(
                    request,
                    f"Webhook event {event.event_id} was already processed (idempotent no-op — zero duplicate side effects).",
                )
            elif outcome == "success":
                messages.success(
                    request,
                    f"Payment succeeded ({payment.transaction_reference})! Order {payment.order.order_number} is CONFIRMED.",
                )
            else:
                messages.warning(
                    request,
                    f"Payment failed ({payment.transaction_reference}). Reserved stock was automatically released.",
                )
        except CommerceHubError as exc:
            messages.error(request, exc.message)
        return redirect("web:payment_gateway", tx_ref=payment.transaction_reference)

    last_event = payment.webhook_events.order_by("-created_at").first()
    return render(
        request,
        "web/payment_gateway.html",
        {"payment": payment, "order": payment.order, "last_event": last_event},
    )


@login_required
def order_list_view(request: HttpRequest) -> HttpResponse:
    qs = (
        Order.objects.filter(customer=request.user)
        .prefetch_related("items", "payments")
        .order_by("-created_at")
    )
    paginator = Paginator(qs, 10)
    page_obj = paginator.get_page(request.GET.get("page"))
    return render(request, "web/orders.html", {"page_obj": page_obj})


@login_required
def order_detail_view(request: HttpRequest, order_number: str) -> HttpResponse:
    order = get_object_or_404(
        Order.objects.select_related("customer").prefetch_related(
            "items",
            "status_history__changed_by",
            "payments__refunds",
        ),
        order_number=order_number,
    )
    if not request.user.is_admin_role and order.customer_id != request.user.id:
        messages.error(request, "You do not have permission to view this order.")
        return redirect("web:order_list")

    if request.method == "POST" and request.POST.get("action") == "cancel":
        reason = request.POST.get("reason", "").strip() or "Cancelled by customer"
        try:
            cancel_order(order_id=order.id, actor=request.user, reason=reason)
            messages.success(request, f"Order {order.order_number} has been cancelled and stock released.")
        except CommerceHubError as exc:
            messages.error(request, exc.message)
        return redirect("web:order_detail", order_number=order.order_number)

    if request.method == "POST" and request.POST.get("action") == "pay_now":
        try:
            payment, _ = initiate_payment(
                order_id=order.id,
                user=request.user,
                idempotency_key=f"retry-{order.order_number}-{uuid.uuid4().hex[:8]}",
            )
            return redirect("web:payment_gateway", tx_ref=payment.transaction_reference)
        except CommerceHubError as exc:
            messages.error(request, exc.message)
            return redirect("web:order_detail", order_number=order.order_number)

    can_cancel = order.status in CUSTOMER_CANCELLABLE_STATUSES
    active_payment = order.payments.filter(status__in=["INITIATED", "PENDING"]).first()
    return render(
        request,
        "web/order_detail.html",
        {
            "order": order,
            "can_cancel": can_cancel,
            "can_pay": order.status == OrderStatus.PENDING,
            "active_payment": active_payment,
        },
    )
