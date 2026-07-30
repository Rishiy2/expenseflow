"""Foreign-exchange rate lookup for normalising expenses to the base currency.

``get_rate`` returns how many units of the base currency (INR) one unit of a
given currency is worth, fetched from an external rate API over ``httpx``. The
base currency resolves to ``1`` without a network call. Any network, HTTP, or
payload problem is surfaced as :class:`FxUnavailable` so callers can degrade
gracefully (leaving ``amount_base_minor`` unset and marking the expense
``fx_unavailable``) instead of failing the whole request.

The API base URL is read from the ``FX_API_URL`` environment variable, defaulting
to a public exchange-rate endpoint for the PoC.
"""

from __future__ import annotations

import os
from decimal import Decimal, InvalidOperation

import httpx

BASE_CURRENCY = "INR"
_DEFAULT_API_URL = "https://open.er-api.com/v6/latest"
_TIMEOUT_SECONDS = 5.0


class FxUnavailable(Exception):
    """Raised when a live FX rate cannot be fetched or parsed."""


def get_rate(currency: str) -> Decimal:
    """Return units of ``INR`` per one unit of ``currency`` as a ``Decimal``.

    The base currency returns ``Decimal(1)`` immediately. For any other currency
    the rate is fetched from ``FX_API_URL``; a network failure, non-2xx
    response, or unexpected/unparseable payload raises :class:`FxUnavailable`.
    """
    code = currency.strip().upper()
    if code == BASE_CURRENCY:
        return Decimal(1)

    base_url = os.getenv("FX_API_URL", _DEFAULT_API_URL)
    try:
        response = httpx.get(f"{base_url}/{code}", timeout=_TIMEOUT_SECONDS)
        response.raise_for_status()
        rate = response.json()["rates"][BASE_CURRENCY]
        return Decimal(str(rate))
    except (httpx.HTTPError, KeyError, TypeError, ValueError, InvalidOperation) as exc:
        raise FxUnavailable(f"could not fetch {code}->{BASE_CURRENCY} rate: {exc}") from exc
