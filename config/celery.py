"""Celery application entrypoint for CommerceHub background workers and Beat scheduler."""

from __future__ import annotations

import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("commercehub")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()
