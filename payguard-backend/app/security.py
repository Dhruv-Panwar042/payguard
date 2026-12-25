import hmac
import os

from fastapi import Header, HTTPException


def require_admin(x_admin_token: str | None = Header(default=None)):
    """Protect write endpoints when ADMIN_TOKEN is set.

    When ADMIN_TOKEN is not set (local development), everything is allowed.
    The environment is read on every request, so tests can change it.
    """
    expected = os.getenv("ADMIN_TOKEN", "")
    if not expected:
        return
    if not x_admin_token or not hmac.compare_digest(x_admin_token.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Missing or invalid admin token")