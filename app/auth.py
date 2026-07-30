"""API-key authentication for write endpoints.

A single shared key guards mutating requests (create / approve / reject). The
expected key is read from the ``API_KEY`` environment variable (loaded via
python-dotenv) and compared against the ``X-API-Key`` request header. A missing,
empty, or mismatched header yields ``401 Unauthorized``.

Reads are intentionally left open — only state-changing endpoints depend on
``require_api_key``.
"""

from __future__ import annotations

import hmac
import os

from fastapi import Header, HTTPException
from fastapi import status as http_status


def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    """Reject the request with ``401`` unless ``X-API-Key`` matches ``API_KEY``.

    The comparison uses :func:`hmac.compare_digest` to avoid leaking the key
    through timing. When ``API_KEY`` is unset the server has no valid key, so
    every write is refused rather than silently allowed.
    """
    expected = os.getenv("API_KEY")
    if not expected or x_api_key is None or not hmac.compare_digest(x_api_key, expected):
        raise HTTPException(
            status_code=http_status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API key",
            headers={"WWW-Authenticate": "X-API-Key"},
        )
