"""
Server-side Shopping Cart & Pricing Engine.

Never trusts client-submitted prices, discounts, or totals: all amounts are
recomputed on the server from authoritative catalog prices and coupon rules.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from django.conf import settings
from django.db import transaction

from apps.accounts.models import User
from apps.cart.models import Cart, CartItem, Coupon
from apps.catalog.models import Product
from apps.common.exceptions import (
    CommerceHubError,
    CouponValidationError,
    InsufficientStockError,
    ProductUnavailableError,
)
from apps.common.utils import quantize_money


@dataclass(frozen=True)
class CartLinePricing:
    item_id: int
    product_id: int
    sku: str
    product_name: str
    unit_price: Decimal
    quantity: int
    line_total: Decimal
    available_stock: int
    is_product_active: bool
    image_url: str


@dataclass(frozen=True)
class CartSummary:
    items: list[CartLinePricing]
    item_count: int
    subtotal: Decimal
    discount_amount: Decimal
    tax_amount: Decimal
    shipping_amount: Decimal
    total_amount: Decimal
    coupon_code: str | None
    coupon_warning: str | None


def get_or_create_cart(user: User) -> Cart:
    cart, _ = Cart.objects.select_related("coupon").get_or_create(user=user)
    return cart


def compute_pricing(
    *,
    subtotal: Decimal,
    coupon: Coupon | None = None,
    strict_coupon: bool = False,
) -> tuple[Decimal, Decimal, Decimal, Decimal, str | None]:
    """
    Pure server-side pricing calculation:
    Returns (discount_amount, tax_amount, shipping_amount, total_amount, coupon_warning).
    """
    subtotal = quantize_money(subtotal)
    discount = Decimal("0.00")
    warning: str | None = None

    if coupon is not None and subtotal > Decimal("0.00"):
        try:
            coupon.validate_for_subtotal(subtotal)
            discount = coupon.calculate_discount(subtotal)
        except CouponValidationError as exc:
            if strict_coupon:
                raise
            warning = exc.message

    taxable = max(Decimal("0.00"), subtotal - discount)
    tax_rate: Decimal = settings.COMMERCE_TAX_RATE
    tax = quantize_money(taxable * tax_rate)

    if subtotal <= Decimal("0.00"):
        shipping = Decimal("0.00")
    elif taxable >= settings.COMMERCE_FREE_SHIPPING_THRESHOLD:
        shipping = Decimal("0.00")
    else:
        shipping = quantize_money(settings.COMMERCE_SHIPPING_FLAT_RATE)

    total = quantize_money(taxable + tax + shipping)
    return discount, tax, shipping, total, warning


def calculate_cart_summary(cart: Cart) -> CartSummary:
    """Load cart items efficiently (no N+1 queries) and compute authoritative server totals."""
    cart_items = list(
        CartItem.objects.filter(cart=cart)
        .select_related("product", "product__category", "product__inventory")
        .order_by("created_at", "id")
    )

    lines: list[CartLinePricing] = []
    subtotal = Decimal("0.00")
    item_count = 0

    for ci in cart_items:
        product = ci.product
        inv = getattr(product, "inventory", None)
        available = inv.available if inv is not None else 0
        line_total = quantize_money(product.price * ci.quantity)
        subtotal += line_total
        item_count += ci.quantity
        lines.append(
            CartLinePricing(
                item_id=ci.id,
                product_id=product.id,
                sku=product.sku,
                product_name=product.name,
                unit_price=product.price,
                quantity=ci.quantity,
                line_total=line_total,
                available_stock=available,
                is_product_active=product.is_active and product.category.is_active,
                image_url=product.display_image_url,
            )
        )

    discount, tax, shipping, total, warning = compute_pricing(
        subtotal=subtotal,
        coupon=cart.coupon,
        strict_coupon=False,
    )

    return CartSummary(
        items=lines,
        item_count=item_count,
        subtotal=quantize_money(subtotal),
        discount_amount=discount,
        tax_amount=tax,
        shipping_amount=shipping,
        total_amount=total,
        coupon_code=cart.coupon.code if cart.coupon else None,
        coupon_warning=warning,
    )


@transaction.atomic
def add_to_cart(*, user: User, product_id: int, quantity: int) -> CartItem:
    if quantity <= 0:
        raise CommerceHubError("Quantity must be at least 1.")

    product = (
        Product.objects.select_related("category", "inventory")
        .filter(id=product_id)
        .first()
    )
    if product is None:
        raise CommerceHubError("Product not found.", status_code=404)
    if not product.is_active or not product.category.is_active:
        raise ProductUnavailableError(f"Product '{product.name}' is currently unavailable.")

    cart = get_or_create_cart(user)
    existing = CartItem.objects.filter(cart=cart, product=product).first()
    desired_qty = (existing.quantity if existing else 0) + quantity

    available = product.inventory.available if hasattr(product, "inventory") else 0
    if desired_qty > available:
        raise InsufficientStockError(
            f"Only {available} unit(s) of '{product.name}' available in stock.",
            details={"sku": product.sku, "requested": desired_qty, "available": available},
        )

    if existing:
        existing.quantity = desired_qty
        existing.save(update_fields=["quantity", "updated_at"])
        return existing

    return CartItem.objects.create(cart=cart, product=product, quantity=quantity)


@transaction.atomic
def update_cart_item(*, user: User, item_id: int, quantity: int) -> CartItem | None:
    cart = get_or_create_cart(user)
    item = (
        CartItem.objects.select_related("product", "product__category", "product__inventory")
        .filter(id=item_id, cart=cart)
        .first()
    )
    if item is None:
        raise CommerceHubError("Cart item not found.", status_code=404)

    if quantity <= 0:
        item.delete()
        return None

    if not item.product.is_active or not item.product.category.is_active:
        raise ProductUnavailableError(f"Product '{item.product.name}' is no longer available.")

    available = item.product.inventory.available if hasattr(item.product, "inventory") else 0
    if quantity > available:
        raise InsufficientStockError(
            f"Only {available} unit(s) of '{item.product.name}' available in stock.",
            details={"sku": item.product.sku, "requested": quantity, "available": available},
        )

    item.quantity = quantity
    item.save(update_fields=["quantity", "updated_at"])
    return item


@transaction.atomic
def remove_cart_item(*, user: User, item_id: int) -> None:
    cart = get_or_create_cart(user)
    deleted, _ = CartItem.objects.filter(id=item_id, cart=cart).delete()
    if deleted == 0:
        raise CommerceHubError("Cart item not found.", status_code=404)


@transaction.atomic
def apply_coupon_to_cart(*, user: User, code: str) -> CartSummary:
    normalized = code.strip().upper()
    if not normalized:
        raise CouponValidationError("Coupon code cannot be empty.")

    coupon = Coupon.objects.filter(code=normalized).first()
    if coupon is None:
        raise CouponValidationError(f"Coupon '{normalized}' does not exist.")

    cart = get_or_create_cart(user)
    summary = calculate_cart_summary(cart)
    if summary.item_count == 0:
        raise CouponValidationError("Add items to your cart before applying a coupon.")

    coupon.validate_for_subtotal(summary.subtotal)
    cart.coupon = coupon
    cart.save(update_fields=["coupon", "updated_at"])
    return calculate_cart_summary(cart)


@transaction.atomic
def remove_coupon_from_cart(*, user: User) -> CartSummary:
    cart = get_or_create_cart(user)
    cart.coupon = None
    cart.save(update_fields=["coupon", "updated_at"])
    return calculate_cart_summary(cart)
