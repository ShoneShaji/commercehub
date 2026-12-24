"""Role-based access decorators for Django web views."""

from __future__ import annotations

import functools
from typing import Callable, TypeVar

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect

F = TypeVar("F", bound=Callable[..., HttpResponse])


def admin_required(view_func: F) -> F:
    """Restrict web dashboard routes strictly to active Admin and Super Admin users."""

    @login_required
    @functools.wraps(view_func)
    def wrapper(request: HttpRequest, *args, **kwargs) -> HttpResponse:
        if not request.user.is_admin_role:
            messages.error(request, "Admin access is required to view the dashboard.")
            return redirect("web:home")
        return view_func(request, *args, **kwargs)

    return wrapper  # type: ignore[return-value]
