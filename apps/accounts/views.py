"""REST API views for authentication, user profiles, addresses, and admin user management."""

from __future__ import annotations

import logging

from django.conf import settings
from django.contrib.auth import logout as django_logout
from django.core.mail import send_mail
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenRefreshView

from apps.accounts.models import Address, User
from apps.accounts.permissions import CanManageUserAccount, IsAdminOrSuperAdmin, IsOwnerOrAdmin
from apps.common.throttling import (
    LoginRateThrottle,
    PasswordResetRateThrottle,
    RegisterRateThrottle,
)
from apps.accounts.serializers import (
    AddressSerializer,
    AdminUserSerializer,
    ChangePasswordSerializer,
    LoginSerializer,
    LogoutSerializer,
    PasswordResetConfirmSerializer,
    PasswordResetRequestSerializer,
    RegisterSerializer,
    UserProfileSerializer,
)

logger = logging.getLogger(__name__)


def _issue_jwt_pair(user: User) -> dict[str, str]:
    refresh = RefreshToken.for_user(user)
    return {
        "refresh": str(refresh),
        "access": str(refresh.access_token),
    }


@extend_schema(tags=["Auth"])
class RegisterView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [RegisterRateThrottle]

    @extend_schema(request=RegisterSerializer, responses={201: dict})
    def post(self, request: Request) -> Response:
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        return Response(
            {
                "user": UserProfileSerializer(user).data,
                "tokens": _issue_jwt_pair(user),
            },
            status=status.HTTP_201_CREATED,
        )


@extend_schema(tags=["Auth"])
class LoginView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [LoginRateThrottle]

    @extend_schema(request=LoginSerializer, responses={200: dict})
    def post(self, request: Request) -> Response:
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user: User = serializer.validated_data["user"]
        return Response(
            {
                "user": UserProfileSerializer(user).data,
                "tokens": _issue_jwt_pair(user),
            },
            status=status.HTTP_200_OK,
        )


@extend_schema(tags=["Auth"])
class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(request=LogoutSerializer, responses={200: dict})
    def post(self, request: Request) -> Response:
        serializer = LogoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        django_logout(request)
        return Response({"detail": "Successfully logged out."}, status=status.HTTP_200_OK)


@extend_schema(tags=["Auth"])
class CustomTokenRefreshView(TokenRefreshView):
    permission_classes = [AllowAny]


@extend_schema(tags=["Auth"])
class ProfileView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(responses={200: UserProfileSerializer})
    def get(self, request: Request) -> Response:
        return Response(UserProfileSerializer(request.user).data)

    @extend_schema(request=UserProfileSerializer, responses={200: UserProfileSerializer})
    def patch(self, request: Request) -> Response:
        serializer = UserProfileSerializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


@extend_schema(tags=["Auth"])
class ChangePasswordView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(request=ChangePasswordSerializer, responses={200: dict})
    def post(self, request: Request) -> Response:
        serializer = ChangePasswordSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        user: User = request.user
        user.set_password(serializer.validated_data["new_password"])
        user.save(update_fields=["password", "updated_at"])
        return Response({"detail": "Password updated successfully."})


@extend_schema(tags=["Auth"])
class PasswordResetRequestView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [PasswordResetRateThrottle]

    @extend_schema(request=PasswordResetRequestSerializer, responses={200: dict})
    def post(self, request: Request) -> Response:
        serializer = PasswordResetRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reset_data = serializer.create_reset_payload()
        if reset_data:
            send_mail(
                subject="CommerceHub Password Reset",
                message=(
                    f"Use uid={reset_data['uid']} and token={reset_data['token']} "
                    "to reset your CommerceHub password."
                ),
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[reset_data["email"]],
                fail_silently=True,
            )
            logger.info("Password reset token generated for %s", reset_data["email"])
        # Always return generic 200 to prevent account enumeration
        return Response(
            {"detail": "If an active account matches that email, password reset instructions have been sent."}
        )


@extend_schema(tags=["Auth"])
class PasswordResetConfirmView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [PasswordResetRateThrottle]

    @extend_schema(request=PasswordResetConfirmSerializer, responses={200: dict})
    def post(self, request: Request) -> Response:
        serializer = PasswordResetConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user: User = serializer.validated_data["user"]
        user.set_password(serializer.validated_data["new_password"])
        user.save(update_fields=["password", "updated_at"])
        return Response({"detail": "Password has been reset successfully."})


@extend_schema(tags=["Addresses"])
class AddressViewSet(viewsets.ModelViewSet):
    """Customer-scoped CRUD for billing/shipping addresses."""

    serializer_class = AddressSerializer
    permission_classes = [IsAuthenticated, IsOwnerOrAdmin]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Address.objects.none()
        return Address.objects.filter(user=self.request.user)


@extend_schema(tags=["Admin Management"])
class AdminUserViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """Admin user management supporting account activation/deactivation and filtering."""

    serializer_class = AdminUserSerializer
    permission_classes = [IsAdminOrSuperAdmin, CanManageUserAccount]
    queryset = User.objects.all()
    http_method_names = ["get", "patch", "post", "head", "options"]
    filterset_fields = ["role", "is_active"]
    search_fields = ["email", "full_name", "phone"]
    ordering_fields = ["created_at", "email", "full_name"]

    @action(detail=True, methods=["post"], url_path="toggle-active")
    def toggle_active(self, request: Request, pk: str | None = None) -> Response:
        target = self.get_object()
        if target.pk == request.user.pk:
            return Response(
                {"error": {"code": "self_deactivation", "message": "You cannot deactivate your own account.", "details": {}}},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if target.is_super_admin and not request.user.is_super_admin:
            return Response(
                {"error": {"code": "forbidden", "message": "Only Super Admins can modify Super Admin accounts.", "details": {}}},
                status=status.HTTP_403_FORBIDDEN,
            )
        target.is_active = not target.is_active
        target.save(update_fields=["is_active", "updated_at"])
        return Response(self.get_serializer(target).data)
