"""Shopping Cart and Admin Coupon REST API views."""

from __future__ import annotations

from dataclasses import asdict

from drf_spectacular.utils import extend_schema
from rest_framework import status, viewsets
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import IsAdminOrSuperAdmin
from apps.cart.models import Coupon
from apps.cart.serializers import (
    AddCartItemSerializer,
    ApplyCouponSerializer,
    CartSummarySerializer,
    CouponSerializer,
    UpdateCartItemSerializer,
)
from apps.cart.services import (
    add_to_cart,
    apply_coupon_to_cart,
    calculate_cart_summary,
    get_or_create_cart,
    remove_cart_item,
    remove_coupon_from_cart,
    update_cart_item,
)


def _cart_response(request: Request, http_status: int = status.HTTP_200_OK) -> Response:
    cart = get_or_create_cart(request.user)
    summary = calculate_cart_summary(cart)
    return Response(CartSummarySerializer(asdict(summary)).data, status=http_status)


@extend_schema(tags=["Cart & Coupons"])
class CartView(APIView):
    """Retrieve the authenticated user's cart with server-recalculated pricing."""

    permission_classes = [IsAuthenticated]

    @extend_schema(responses={200: CartSummarySerializer})
    def get(self, request: Request) -> Response:
        return _cart_response(request)


@extend_schema(tags=["Cart & Coupons"])
class CartItemCreateView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(request=AddCartItemSerializer, responses={201: CartSummarySerializer})
    def post(self, request: Request) -> Response:
        serializer = AddCartItemSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        add_to_cart(
            user=request.user,
            product_id=serializer.validated_data["product_id"],
            quantity=serializer.validated_data["quantity"],
        )
        return _cart_response(request, status.HTTP_201_CREATED)


@extend_schema(tags=["Cart & Coupons"])
class CartItemDetailView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(request=UpdateCartItemSerializer, responses={200: CartSummarySerializer})
    def patch(self, request: Request, item_id: int) -> Response:
        serializer = UpdateCartItemSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        update_cart_item(
            user=request.user,
            item_id=item_id,
            quantity=serializer.validated_data["quantity"],
        )
        return _cart_response(request)

    @extend_schema(responses={200: CartSummarySerializer})
    def delete(self, request: Request, item_id: int) -> Response:
        remove_cart_item(user=request.user, item_id=item_id)
        return _cart_response(request)


@extend_schema(tags=["Cart & Coupons"])
class ApplyCouponView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(request=ApplyCouponSerializer, responses={200: CartSummarySerializer})
    def post(self, request: Request) -> Response:
        serializer = ApplyCouponSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        summary = apply_coupon_to_cart(user=request.user, code=serializer.validated_data["code"])
        return Response(CartSummarySerializer(asdict(summary)).data, status=status.HTTP_200_OK)


@extend_schema(tags=["Cart & Coupons"])
class RemoveCouponView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(request=None, responses={200: CartSummarySerializer})
    def post(self, request: Request) -> Response:
        summary = remove_coupon_from_cart(user=request.user)
        return Response(CartSummarySerializer(asdict(summary)).data, status=status.HTTP_200_OK)


@extend_schema(tags=["Admin Management"])
class AdminCouponViewSet(viewsets.ModelViewSet):
    """Admin CRUD for promotional coupons."""

    serializer_class = CouponSerializer
    permission_classes = [IsAdminOrSuperAdmin]
    queryset = Coupon.objects.all()
    filterset_fields = ["is_active", "discount_type"]
    search_fields = ["code", "description"]
    ordering_fields = ["created_at", "valid_until", "times_used"]
