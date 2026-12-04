"""Request dependencies: optional bearer-token protection."""
from __future__ import annotations

import hmac

from fastapi import Header, HTTPException, status

from ..config import get_config


def require_token(authorization: str | None = Header(default=None)) -> None:
    """When ``APP_ACCESS_TOKEN`` is set, every API call must send ``Authorization: Bearer <token>``.

    The Next.js server adds the header when it proxies ``/api/*``, so the token never
    reaches the browser.
    """
    token = get_config().access_token
    if not token:
        return
    supplied = (authorization or "").removeprefix("Bearer ").strip()
    if not hmac.compare_digest(supplied.encode(), token.encode()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing or invalid access token")
