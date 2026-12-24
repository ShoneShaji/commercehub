"""Root URL configuration for CommerceHub."""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularRedocView,
    SpectacularSwaggerView,
)

from apps.common.views import HealthCheckView

urlpatterns = [
    # Health checks (for Docker, Nginx, Railway)
    path("health/", HealthCheckView.as_view(), name="health-check"),
    path("api/health/", HealthCheckView.as_view(), name="api-health-check"),
    # Django built-in admin (secondary to custom /dashboard/)
    path("django-admin/", admin.site.urls),
    # OpenAPI / Swagger Documentation
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
    path("api/redoc/", SpectacularRedocView.as_view(url_name="schema"), name="redoc"),
    # REST API v1 endpoints
    path("api/auth/", include("apps.accounts.urls")),
    path("api/", include("apps.catalog.urls")),
    path("api/", include("apps.cart.urls")),
    path("api/", include("apps.orders.urls")),
    path("api/", include("apps.payments.urls")),
    path("api/admin/inventory/", include("apps.inventory.urls")),
    path("api/admin/", include("apps.analytics.urls")),
    # Customer Storefront & Admin Dashboard Web UI
    path("", include("apps.web.urls")),
]

if settings.DEBUG or not settings.USE_S3_MEDIA:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
