"""Serializers for authentication, profile management, addresses, and admin user management."""

from __future__ import annotations

from django.contrib.auth import authenticate
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework_simplejwt.tokens import RefreshToken

from apps.accounts.models import Address, User, UserRole


class UserProfileSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ("id", "email", "full_name", "phone", "role", "is_active", "created_at", "updated_at")
        read_only_fields = ("id", "email", "role", "is_active", "created_at", "updated_at")


class AdminUserSerializer(serializers.ModelSerializer):
    """Admin serializer enforcing strict role-hierarchy and self-protection boundaries."""

    class Meta:
        model = User
        fields = ("id", "email", "full_name", "phone", "role", "is_active", "last_login", "created_at")
        read_only_fields = ("id", "email", "last_login", "created_at")

    def validate_role(self, value: str) -> str:
        request = self.context.get("request")
        actor = getattr(request, "user", None) if request else None
        if actor is not None and not actor.is_super_admin:
            if self.instance is None and value != UserRole.CUSTOMER:
                raise PermissionDenied("Only Super Admins can assign Admin or Super Admin roles.")
            if self.instance is not None and value != self.instance.role:
                raise PermissionDenied("Only Super Admins can change user roles.")
        return value

    def validate(self, attrs: dict) -> dict:
        request = self.context.get("request")
        actor = getattr(request, "user", None) if request else None
        target: User | None = self.instance

        if actor is not None and target is not None:
            if target.is_super_admin and not actor.is_super_admin:
                raise PermissionDenied("Only Super Admins can modify Super Admin accounts.")

            if "role" in attrs and attrs["role"] != target.role:
                if not actor.is_super_admin:
                    raise PermissionDenied("Only Super Admins can change user roles.")
                if target.pk == actor.pk:
                    raise serializers.ValidationError({"role": "You cannot change your own role."})

            if target.pk == actor.pk and attrs.get("is_active") is False:
                raise serializers.ValidationError({"is_active": "You cannot deactivate your own account."})

        return attrs

    def update(self, instance: User, validated_data: dict) -> User:
        if "role" in validated_data:
            new_role = validated_data["role"]
            instance.is_staff = new_role in {UserRole.ADMIN, UserRole.SUPER_ADMIN}
            instance.is_superuser = new_role == UserRole.SUPER_ADMIN
        return super().update(instance, validated_data)


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, min_length=8)
    password_confirm = serializers.CharField(write_only=True, min_length=8)

    class Meta:
        model = User
        fields = ("email", "full_name", "phone", "password", "password_confirm")

    def validate_email(self, value: str) -> str:
        normalized = value.strip().lower()
        if User.objects.filter(email=normalized).exists():
            raise serializers.ValidationError("An account with this email already exists.")
        return normalized

    def validate(self, attrs: dict) -> dict:
        if attrs["password"] != attrs["password_confirm"]:
            raise serializers.ValidationError({"password_confirm": "Passwords do not match."})
        validate_password(attrs["password"])
        return attrs

    def create(self, validated_data: dict) -> User:
        validated_data.pop("password_confirm")
        password = validated_data.pop("password")
        # Always force CUSTOMER role on public registration (never allow privilege escalation)
        return User.objects.create_user(
            password=password,
            role=UserRole.CUSTOMER,
            **validated_data,
        )


class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True)

    def validate(self, attrs: dict) -> dict:
        email = attrs["email"].strip().lower()
        password = attrs["password"]
        user = User.objects.filter(email=email).first()
        if user is not None and not user.is_active:
            raise serializers.ValidationError("This account has been deactivated. Contact support.")
        authenticated = authenticate(username=email, password=password)
        if authenticated is None:
            raise serializers.ValidationError("Invalid email or password.")
        attrs["user"] = authenticated
        return attrs


class LogoutSerializer(serializers.Serializer):
    refresh = serializers.CharField(required=False, allow_blank=True)

    def save(self, **kwargs) -> None:
        token_str = self.validated_data.get("refresh")
        if token_str:
            try:
                token = RefreshToken(token_str)
                token.blacklist()
            except Exception as exc:
                raise serializers.ValidationError({"refresh": "Invalid or expired refresh token."}) from exc


class ChangePasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField(write_only=True)
    new_password = serializers.CharField(write_only=True, min_length=8)
    new_password_confirm = serializers.CharField(write_only=True, min_length=8)

    def validate_current_password(self, value: str) -> str:
        user: User = self.context["request"].user
        if not user.check_password(value):
            raise serializers.ValidationError("Current password is incorrect.")
        return value

    def validate(self, attrs: dict) -> dict:
        if attrs["new_password"] != attrs["new_password_confirm"]:
            raise serializers.ValidationError({"new_password_confirm": "New passwords do not match."})
        validate_password(attrs["new_password"], user=self.context["request"].user)
        return attrs


class PasswordResetRequestSerializer(serializers.Serializer):
    email = serializers.EmailField()

    def create_reset_payload(self) -> dict[str, str] | None:
        email = self.validated_data["email"].strip().lower()
        user = User.objects.filter(email=email, is_active=True).first()
        if user is None:
            return None
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        token = default_token_generator.make_token(user)
        return {"uid": uid, "token": token, "email": user.email}


class PasswordResetConfirmSerializer(serializers.Serializer):
    uid = serializers.CharField()
    token = serializers.CharField()
    new_password = serializers.CharField(write_only=True, min_length=8)
    new_password_confirm = serializers.CharField(write_only=True, min_length=8)

    def validate(self, attrs: dict) -> dict:
        if attrs["new_password"] != attrs["new_password_confirm"]:
            raise serializers.ValidationError({"new_password_confirm": "Passwords do not match."})
        try:
            user_id = force_str(urlsafe_base64_decode(attrs["uid"]))
            user = User.objects.get(pk=user_id, is_active=True)
        except Exception as exc:
            raise serializers.ValidationError({"uid": "Invalid password reset link."}) from exc

        if not default_token_generator.check_token(user, attrs["token"]):
            raise serializers.ValidationError({"token": "Invalid or expired password reset token."})

        validate_password(attrs["new_password"], user=user)
        attrs["user"] = user
        return attrs


class AddressSerializer(serializers.ModelSerializer):
    class Meta:
        model = Address
        fields = (
            "id",
            "label",
            "address_type",
            "recipient_name",
            "phone",
            "line1",
            "line2",
            "city",
            "state",
            "postal_code",
            "country",
            "is_default",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "created_at", "updated_at")

    def create(self, validated_data: dict) -> Address:
        user = self.context["request"].user
        if validated_data.get("is_default"):
            Address.objects.filter(user=user, is_default=True).update(is_default=False)
        return Address.objects.create(user=user, **validated_data)

    def update(self, instance: Address, validated_data: dict) -> Address:
        if validated_data.get("is_default"):
            Address.objects.filter(user=instance.user, is_default=True).exclude(pk=instance.pk).update(
                is_default=False
            )
        return super().update(instance, validated_data)
