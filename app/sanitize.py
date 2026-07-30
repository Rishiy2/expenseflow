"""PII redaction for free-text expense fields.

Provides ``mask_pii`` to redact emails, Indian PAN numbers, phone numbers, and
long digit runs that look like card or account numbers from a string, replacing
each match with a typed placeholder (``[EMAIL]``, ``[PAN]``, ``[PHONE]``,
``[CARD]``), and ``mask_expense`` to apply that redaction to an expense record's
``description`` field.

Only free text is masked. Structured numeric fields such as ``amount_minor`` and
``amount_base_minor`` are never touched — those are real, non-sensitive values
the rest of the app depends on.

Detection is regex-based and best-effort (PoC quality), not a guarantee. The
patterns are applied in a fixed order — email, then PAN, then card, then phone —
so that a space- or hyphen-grouped card number (e.g. ``4111 1111 1111 1111``) is
redacted as ``[CARD]`` before the phone pattern can claim it. PAN is
alphanumeric, so it never overlaps the pure-digit card/phone patterns.
"""

from __future__ import annotations

import re

# name@host.tld, allowing the usual local-part and subdomain characters.
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

# Indian PAN: five letters, four digits, one letter (e.g. AAWFP4059B). Matched
# case-insensitively; word boundaries keep it from clipping longer tokens.
_PAN_RE = re.compile(r"\b[A-Za-z]{5}[0-9]{4}[A-Za-z]\b")

# 13-19 digit runs, optionally grouped by single spaces or hyphens. Covers most
# card numbers (13-19 digits) and long account numbers.
_CARD_RE = re.compile(r"\b\d(?:[ -]?\d){12,18}\b")

# Phone numbers: an optional +country code and/or parenthesised area code
# followed by 2-4 digit groups separated by spaces, dots, or hyphens; or a bare
# 10-11 digit run. Kept below the card length range so the two do not overlap.
_PHONE_RE = re.compile(
    r"""
    (?<!\w)
    (?:
        (?:\+\d{1,3}[\s.-]?)?             # optional country code, e.g. +91
        (?:\(\d{1,4}\)[\s.-]?)?           # optional parenthesised area code
        \d{2,5}(?:[\s.-]\d{2,5}){1,3}     # 2-4 groups (2-5 digits each) joined by separators
      |
        \+?\d{10,11}                      # or a bare 10-11 digit run
    )
    (?!\w)
    """,
    re.VERBOSE,
)


def mask_pii(text: str) -> str:
    """Redact emails, PAN numbers, phone numbers, and card/account-like digit runs.

    Each match is replaced by a typed placeholder: ``[EMAIL]``, ``[PAN]``,
    ``[PHONE]``, or ``[CARD]``. Substitution order is email, then PAN, then card,
    then phone, so a grouped card number is not misread as a phone number. Short
    numbers (amounts, small counts) are left untouched.
    """
    text = _EMAIL_RE.sub("[EMAIL]", text)
    text = _PAN_RE.sub("[PAN]", text)
    text = _CARD_RE.sub("[CARD]", text)
    text = _PHONE_RE.sub("[PHONE]", text)
    return text


def mask_expense(expense: dict) -> dict:
    """Return a copy of ``expense`` with its ``description`` field masked.

    Only ``description`` is passed through :func:`mask_pii`; every other field —
    including structured numeric fields like ``amount_base_minor`` — is copied
    unchanged. A missing or non-string ``description`` is left as-is.
    """
    masked = dict(expense)
    description = masked.get("description")
    if isinstance(description, str):
        masked["description"] = mask_pii(description)
    return masked
