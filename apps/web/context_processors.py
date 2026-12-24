"""Template context processors providing live cart badge count and top-level categories."""

from __future__ import annotations

from typing import Any

from django.db.models import Sum
from django.http import HttpRequest

from apps.cart.models import CartItem


def commerce_context(request: HttpRequest) -> dict[str, Any]:
    cart_count = 0
    if request.user.is_authenticated:
        cart_count = (
            CartItem.objects.filter(cart__user=request.user).aggregate(total=Sum("quantity"))["total"]
            or 0
        )
    return {
        "cart_item_count": cart_count,
    }
