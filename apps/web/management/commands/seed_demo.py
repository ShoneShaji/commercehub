"""
Idempotent demo data seeder for local development and evaluation.

Reads optional credentials from environment variables (never commits real secrets):
    SEED_ADMIN_EMAIL / SEED_ADMIN_PASSWORD
    SEED_CUSTOMER_EMAIL / SEED_CUSTOMER_PASSWORD
"""

from __future__ import annotations

import os
from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.accounts.models import Address, User, UserRole
from apps.cart.models import Coupon, DiscountType
from apps.catalog.models import Category, Product
from apps.inventory.services import adjust_stock


class Command(BaseCommand):
    help = "Seed realistic categories, products, inventory, coupons, and demo accounts idempotently."

    def handle(self, *args, **options) -> None:
        admin_email = os.getenv("SEED_ADMIN_EMAIL", "admin@commercehub.demo")
        admin_password = os.getenv("SEED_ADMIN_PASSWORD", "ChangeMeAdmin123!")
        customer_email = os.getenv("SEED_CUSTOMER_EMAIL", "customer@commercehub.demo")
        customer_password = os.getenv("SEED_CUSTOMER_PASSWORD", "ChangeMeCustomer123!")

        admin_user, created = User.objects.get_or_create(
            email=admin_email,
            defaults={
                "full_name": "CommerceHub Admin",
                "role": UserRole.SUPER_ADMIN,
                "is_staff": True,
                "is_superuser": True,
            },
        )
        if created:
            admin_user.set_password(admin_password)
            admin_user.save()

        customer_user, created = User.objects.get_or_create(
            email=customer_email,
            defaults={
                "full_name": "Alex Rivera",
                "phone": "+1-555-0192",
                "role": UserRole.CUSTOMER,
            },
        )
        if created:
            customer_user.set_password(customer_password)
            customer_user.save()

        Address.objects.get_or_create(
            user=customer_user,
            label="Home",
            defaults={
                "recipient_name": "Alex Rivera",
                "phone": "+1-555-0192",
                "line1": "742 Evergreen Terrace",
                "city": "Austin",
                "state": "TX",
                "postal_code": "78701",
                "country": "US",
                "is_default": True,
            },
        )

        # Categories & subcategories
        electronics, _ = Category.objects.get_or_create(
            slug="electronics",
            defaults={"name": "Electronics", "description": "Consumer hardware & audio gear."},
        )
        audio, _ = Category.objects.get_or_create(
            slug="audio",
            defaults={"name": "Audio & Headphones", "parent": electronics},
        )
        peripherals, _ = Category.objects.get_or_create(
            slug="peripherals",
            defaults={"name": "Desk Peripherals", "parent": electronics},
        )
        apparel, _ = Category.objects.get_or_create(
            slug="apparel",
            defaults={"name": "Apparel", "description": "Everyday minimalist essentials."},
        )
        home_office, _ = Category.objects.get_or_create(
            slug="home-office",
            defaults={"name": "Home Office", "description": "Ergonomic studio accessories."},
        )

        catalog_seed = [
            ("CH-AUD-001", "Studio ANC Wireless Headphones", audio, Decimal("249.00"), 18, 5,
             "Active noise cancellation, 40-hour battery life, and lossless USB-C audio.",
             "https://images.unsplash.com/photo-1505740420928-5e560c06d30e?auto=format&fit=crop&w=800&q=80"),
            ("CH-AUD-002", "Pocket Hi-Fi Earbuds Pro", audio, Decimal("129.00"), 3, 5,
             "Low-stock flagship earbuds with spatial audio and Qi charging case.",
             "https://images.unsplash.com/photo-1590658268037-6bf12165a8df?auto=format&fit=crop&w=800&q=80"),
            ("CH-PER-001", "Tactile 75% Mechanical Keyboard", peripherals, Decimal("165.00"), 25, 5,
             "Hot-swappable aluminum chassis with PBT keycaps and tri-mode wireless.",
             "https://images.unsplash.com/photo-1587829741301-dc798b83add3?auto=format&fit=crop&w=800&q=80"),
            ("CH-PER-002", "Precision Ergonomic Vertical Mouse", peripherals, Decimal("79.50"), 40, 8,
             "4000 DPI optical sensor engineered for all-day wrist comfort.",
             "https://images.unsplash.com/photo-1527864550417-7fd91fc51a46?auto=format&fit=crop&w=800&q=80"),
            ("CH-OFF-001", "Minimalist Walnut Desk Shelf", home_office, Decimal("189.00"), 12, 4,
             "Solid American walnut monitor riser with concealed cable routing.",
             "https://images.unsplash.com/photo-1518455027359-f3f8164ba6bd?auto=format&fit=crop&w=800&q=80"),
            ("CH-OFF-002", "LED Architect Task Lamp", home_office, Decimal("89.00"), 2, 5,
             "CRI 97+ glare-free illumination with stepless color temperature control.",
             "https://images.unsplash.com/photo-1507473885765-e6ed057f782c?auto=format&fit=crop&w=800&q=80"),
            ("CH-APP-001", "Heavyweight Merino Crewneck", apparel, Decimal("98.00"), 30, 6,
             "Breathable 100% extra-fine merino wool knit for year-round layering.",
             "https://images.unsplash.com/photo-1521572163474-6864f9cf17ab?auto=format&fit=crop&w=800&q=80"),
            ("CH-APP-002", "Weatherproof Commuter Backpack", apparel, Decimal("145.00"), 1, 5,
             "Last unit in stock! Ideal for testing concurrent checkout protection.",
             "https://images.unsplash.com/photo-1553062407-98eeb64c6a62?auto=format&fit=crop&w=800&q=80"),
        ]

        for sku, name, cat, price, stock, threshold, desc, img in catalog_seed:
            product, p_created = Product.objects.get_or_create(
                sku=sku,
                defaults={
                    "name": name,
                    "category": cat,
                    "price": price,
                    "description": desc,
                    "image_url": img,
                },
            )
            if p_created and stock > 0:
                adjust_stock(
                    product_id=product.id,
                    quantity_delta=stock,
                    reason="Initial demo catalog seed",
                    actor=admin_user,
                    low_stock_threshold=threshold,
                )

        now = timezone.now()
        Coupon.objects.get_or_create(
            code="WELCOME10",
            defaults={
                "description": "10% off orders over $50 (max $50 discount)",
                "discount_type": DiscountType.PERCENTAGE,
                "discount_value": Decimal("10.00"),
                "min_order_value": Decimal("50.00"),
                "max_discount_amount": Decimal("50.00"),
                "valid_from": now - timedelta(days=1),
                "valid_until": now + timedelta(days=180),
                "usage_limit": 500,
                "is_active": True,
            },
        )
        Coupon.objects.get_or_create(
            code="SAVE25",
            defaults={
                "description": "$25 off orders over $150",
                "discount_type": DiscountType.FIXED,
                "discount_value": Decimal("25.00"),
                "min_order_value": Decimal("150.00"),
                "valid_from": now - timedelta(days=1),
                "valid_until": now + timedelta(days=180),
                "usage_limit": 100,
                "is_active": True,
            },
        )

        self.stdout.write(self.style.SUCCESS("CommerceHub demo seed complete."))
