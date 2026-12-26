"""Periodic Celery tasks for transactional inventory maintenance."""

from __future__ import annotations

import logging

from celery import shared_task
from django.db import OperationalError

from apps.inventory.services import release_expired_reservations

logger = logging.getLogger(__name__)


@shared_task(
    bind=True,
    name="apps.inventory.tasks.release_expired_reservations_task",
    autoretry_for=(OperationalError,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 3},
)
def release_expired_reservations_task(self) -> dict[str, int]:
    """
    Periodically sweep expired ACTIVE stock reservations, release reserved stock,
    and cancel their overdue PENDING orders.
    """
    released = release_expired_reservations()
    if released > 0:
        logger.info("Periodic cleanup released %d expired stock reservation(s).", released)
    return {"released_reservations": released}
