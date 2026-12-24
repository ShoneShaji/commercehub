"""Payment routes under /api/payments/."""

from django.urls import include, path
from rest_framework.routers import DefaultRouter

from apps.payments.views import InitiatePaymentView, PaymentViewSet, PaymentWebhookView

router = DefaultRouter()
router.register("payments", PaymentViewSet, basename="payment")

urlpatterns = [
    path("payments/initiate/", InitiatePaymentView.as_view(), name="payment-initiate"),
    path("payments/webhook/", PaymentWebhookView.as_view(), name="payment-webhook"),
    path("", include(router.urls)),
]
