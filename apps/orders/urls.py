"""Checkout and Order routes under /api/."""

from django.urls import include, path
from rest_framework.routers import DefaultRouter

from apps.orders.views import CheckoutView, OrderViewSet

router = DefaultRouter()
router.register("orders", OrderViewSet, basename="order")

urlpatterns = [
    path("checkout/", CheckoutView.as_view(), name="checkout"),
    path("", include(router.urls)),
]
