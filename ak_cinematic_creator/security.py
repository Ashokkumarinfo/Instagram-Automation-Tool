"""Lightweight CSRF protection for the local dashboard.

The dashboard is single-user and local, but form tokens stop accidental
cross-origin POSTs (e.g. a malicious page opened in the same browser).
"""

from __future__ import annotations

import hmac
import secrets

from flask import abort, request, session


def _token() -> str:
    token = session.get("_csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf"] = token
    return token


def init_csrf(app) -> None:
    app.jinja_env.globals["csrf_token"] = _token

    @app.before_request
    def _check():
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            supplied = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
            expected = session.get("_csrf", "")
            if not supplied or not expected or not hmac.compare_digest(supplied, expected):
                abort(400, description="Missing or invalid CSRF token")
