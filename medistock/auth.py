"""Authentication and Role-Based Access Control (RBAC) utilities."""

from __future__ import annotations

from functools import wraps
from typing import Callable

from flask import current_app, flash, g, redirect, render_template, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

VALID_ROLES = ("admin", "pharmacist", "staff")


def hash_password(password: str) -> str:
    """Hash a plaintext password using Werkzeug PBKDF2/scrypt."""
    return generate_password_hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    """Verify a plaintext password against a stored hash."""
    if not password_hash or not password:
        return False
    return check_password_hash(password_hash, password)


def load_logged_in_user() -> None:
    """Load the authenticated user from session into flask.g."""
    user_id = session.get("user_id")
    if not user_id:
        g.current_user = None
        return

    storage = current_app.extensions["storage"]
    user = storage.get_user_by_id(user_id)
    if user is None:
        session.clear()
        g.current_user = None
    else:
        g.current_user = user


def login_required(view: Callable) -> Callable:
    """Require an authenticated user session."""

    @wraps(view)
    def wrapped_view(*args, **kwargs):
        if g.get("current_user") is None:
            flash("Please sign in to access MediStock.", "warning")
            return redirect(url_for("main.login"))
        return view(*args, **kwargs)

    return wrapped_view


def role_required(*allowed_roles: str) -> Callable:
    """Restrict access to users possessing one of the specified roles."""

    def decorator(view: Callable) -> Callable:
        @wraps(view)
        def wrapped_view(*args, **kwargs):
            user = g.get("current_user")
            if user is None:
                flash("Please sign in to continue.", "warning")
                return redirect(url_for("main.login"))
            if user.get("role") not in allowed_roles:
                return (
                    render_template(
                        "error.html",
                        code=403,
                        title="Access Denied",
                        message=(
                            f"Your role ({user.get('role')}) does not have permission "
                            f"to perform this action. Required: {', '.join(allowed_roles)}."
                        ),
                    ),
                    403,
                )
            return view(*args, **kwargs)

        return wrapped_view

    return decorator
