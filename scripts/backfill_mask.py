"""One-time backfill: redact PII from existing expense descriptions.

Masking is now applied on write (see app/routes.create_expense), but rows created
before that change hold raw PII. This script runs ``mask_pii`` over every stored
description and persists the redacted value. It is idempotent — masking
already-masked text is a no-op — so it is safe to re-run.

Usage:  python -m scripts.backfill_mask
"""

from __future__ import annotations

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Expense
from app.sanitize import mask_pii


def main() -> None:
    """Redact PII in every stored description, reporting how many rows changed."""
    changed = 0
    with SessionLocal() as db:
        for expense in db.scalars(select(Expense).order_by(Expense.id)):
            masked = mask_pii(expense.description)
            if masked != expense.description:
                print(f"  #{expense.id}: {expense.description!r} -> {masked!r}")
                expense.description = masked
                changed += 1
        db.commit()
    print(f"Backfill complete: {changed} row(s) redacted.")


if __name__ == "__main__":
    main()
