"""Access guard for the optional admin area.

The admin area is hidden (404) unless explicitly enabled with a non-empty token.
A missing or wrong token receives 401; comparisons use constant-time secrets.
"""
import secrets

from fastapi import Header, HTTPException

from app.core.config import settings


def require_admin(x_admin_token: str | None = Header(default=None)) -> None:
    if not settings.admin_enabled or not settings.admin_token.get_secret_value():
        raise HTTPException(status_code=404, detail="Not Found")
    expected = settings.admin_token.get_secret_value()
    if x_admin_token is None or not secrets.compare_digest(
        x_admin_token.encode("utf-8"), expected.encode("utf-8"),
    ):
        raise HTTPException(status_code=401, detail="Admin access required")
