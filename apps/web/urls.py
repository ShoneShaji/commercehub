"""Web URLs for Customer Storefront and Admin Dashboard."""

from django.urls import path

from apps.web import dashboard_views, views

app_name = "web"

urlpatterns = [
    # Customer Storefront
    path("", views.home, name="home"),
    path("products/<slug:slug>/", views.product_detail, name="product_detail"),
    path("register/", views.register_view, name="register"),
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("account/", views.account_view, name="account"),
    # Cart & Checkout
    path("cart/", views.cart_view, name="cart"),
    path("cart/add/<int:product_id>/", views.cart_add, name="cart_add"),
    path("cart/update/<int:item_id>/", views.cart_update, name="cart_update"),
    path("cart/remove/<int:item_id>/", views.cart_remove, name="cart_remove"),
    path("cart/coupon/", views.cart_coupon, name="cart_coupon"),
    path("checkout/", views.checkout_view, name="checkout"),
    # Simulated Payment Gateway & Orders
    path("payments/<str:tx_ref>/", views.payment_gateway_view, name="payment_gateway"),
    path("orders/", views.order_list_view, name="order_list"),
    path("orders/<str:order_number>/", views.order_detail_view, name="order_detail"),
    # Admin Dashboard
    path("dashboard/", dashboard_views.dashboard_home, name="dashboard_home"),
    path("dashboard/products/", dashboard_views.dashboard_products, name="dashboard_products"),
    path("dashboard/inventory/", dashboard_views.dashboard_inventory, name="dashboard_inventory"),
    path("dashboard/orders/", dashboard_views.dashboard_orders, name="dashboard_orders"),
    path("dashboard/coupons/", dashboard_views.dashboard_coupons, name="dashboard_coupons"),
    path("dashboard/payments/", dashboard_views.dashboard_payments, name="dashboard_payments"),
    path("dashboard/customers/", dashboard_views.dashboard_customers, name="dashboard_customers"),
]
