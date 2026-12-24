"""Management command to release expired checkout stock reservations."""

from django.core.management.base import BaseCommand

from apps.inventory.services import release_expired_reservations


class Command(BaseCommand):
    help = "Release expired stock reservations and cancel overdue PENDING orders."

    def handle(self, *args, **options) -> None:
        count = release_expired_reservations()
        self.stdout.write(self.style.SUCCESS(f"Released {count} expired stock reservation(s)."))
