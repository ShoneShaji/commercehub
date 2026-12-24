"""Cart and Coupon API routes under /api/."""

from django.urls import include, path
from rest_framework.routers import DefaultRouter

from apps.cart.views import (
    AdminCouponViewSet,
    ApplyCouponView,
    CartItemCreateView,
    CartItemDetailView,
    CartView,
    RemoveCouponView,
)

router = DefaultRouter()
router.register("admin/coupons", AdminCouponViewSet, basename="admin-coupon")

urlpatterns = [
    path("cart/", CartView.as_view(), name="cart-detail"),
    path("cart/items/", CartItemCreateView.as_view(), name="cart-item-create"),
    path("cart/items/<int:item_id>/", CartItemDetailView.as_view(), name="cart-item-detail"),
    path("cart/apply-coupon/", ApplyCouponView.as_view(), name="cart-apply-coupon"),
    path("cart/remove-coupon/", RemoveCouponView.as_view(), name="cart-remove-coupon"),
    path("", include(router.urls)),
]
