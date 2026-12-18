"""Login, password hashing and role-based access control."""
import secrets
from functools import wraps

from flask import abort, flash, g, redirect, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from .db import query_one

# What each role is allowed to do. "admin" can do everything.
ROLE_PERMISSIONS = {
    "admin": {"*"},
    "pharmacist": {
        "medicines.write", "stock.receive", "sales.create", "sales.return",
        "suppliers.write",
    },
    "sales": {"sales.create"},
    "inventory": {"medicines.write", "stock.receive", "suppliers.write"},
    "viewer": set(),
}


def hash_password(password):
    return generate_password_hash(password)


def verify_password(password, password_hash):
    return check_password_hash(password_hash, password)


def can(permission):
    user = getattr(g, "user", None)
    if not user:
        return False
    allowed = ROLE_PERMISSIONS.get(user["role"], set())
    return "*" in allowed or permission in allowed


def load_current_user():
    """Attach the logged-in user (re-checked in the database) to flask.g."""
    g.user = None
    user_id = session.get("user_id")
    if user_id:
        user = query_one(
            """SELECT u.*, r.name AS role FROM users u
               JOIN roles r ON r.id = u.role_id
               WHERE u.id = %s AND u.is_active""",
            (user_id,),
        )
        g.user = user
        if not user:
            session.clear()


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not g.user:
            if request.path.startswith("/api/"):
                return {"error": "Login required."}, 401
            flash("Please log in first.", "warning")
            return redirect(url_for("views.login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


def permission_required(permission):
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if not can(permission):
                if request.path.startswith("/api/"):
                    return {"error": "Your role cannot do this."}, 403
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


def csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return session["csrf_token"]


def check_csrf():
    """Protect HTML form posts. JSON API calls use the session cookie with
    SameSite=Lax and are checked by role instead."""
    if request.method == "POST" and not request.path.startswith("/api/"):
        sent = request.form.get("csrf_token", "")
        if not secrets.compare_digest(sent, session.get("csrf_token", "")):
            abort(400, "Invalid form token. Go back and try again.")
