"""HTTP endpoints for ExpenseFlow.

The router exposes the expense journey: submit, list, fetch, approve, reject.
FX conversion is stubbed for now (see the TODO in ``create_expense``) — the
base amount is set equal to the original amount until ``app/fx.py`` lands.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi import status as http_status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import fx
from app.auth import require_api_key
from app.db import get_db
from app.insights import generate_insight
from app.models import ApprovalStatus, ConversionStatus, Expense
from app.sanitize import mask_pii
from app.schemas import DecisionRequest, ExpenseCreate, ExpenseOut

router = APIRouter(prefix="/expenses", tags=["expenses"])
reports_router = APIRouter(prefix="/reports", tags=["reports"])


def _masked_out(expense: Expense) -> ExpenseOut:
    """Serialise an expense to ``ExpenseOut`` with its ``description`` PII-redacted.

    A read-side safety net: even if a raw (unmasked) row exists in the DB, PII
    never leaves the API. Masking already-masked text is a no-op, so this is safe
    to apply unconditionally. The ORM instance itself is not mutated.
    """
    out = ExpenseOut.model_validate(expense)
    return out.model_copy(update={"description": mask_pii(out.description)})


def _get_expense_or_404(db: Session, expense_id: int) -> Expense:
    """Return the expense with ``expense_id`` or raise ``404 Not Found``."""
    expense = db.get(Expense, expense_id)
    if expense is None:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"Expense {expense_id} not found",
        )
    return expense


def assert_pending(expense: Expense) -> None:
    """Guard the approval state machine: only a PENDING expense may be decided.

    Approving or rejecting an already-decided expense raises ``409 Conflict``
    rather than silently overwriting the original decision.
    """
    if expense.status is not ApprovalStatus.pending:
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail=f"Expense {expense.id} is already {expense.status.value}",
        )


@router.post(
    "",
    response_model=ExpenseOut,
    status_code=http_status.HTTP_201_CREATED,
    dependencies=[Depends(require_api_key)],
)
def create_expense(payload: ExpenseCreate, db: Session = Depends(get_db)) -> ExpenseOut:
    """Submit a new expense (requires a valid ``X-API-Key``).

    Records the expense with approval ``status=pending`` and normalises the
    amount to the base currency (INR) using the FX rate from ``app/fx.py``. If
    the rate API is unreachable the expense is still stored, with
    ``amount_base_minor`` left NULL and ``conversion_status=fx_unavailable`` so
    it can be reconverted later.
    """
    expense = Expense(
        # Redact PII (emails, phone numbers, card/account digit runs) on write so
        # sensitive free text is never persisted raw. See app/sanitize.py.
        description=mask_pii(payload.description),
        amount_minor=payload.amount_minor,
        currency=payload.currency,
        # TODO(FX): look up the real minor-unit exponent per currency (2 for
        # USD, 0 for JPY) when conversion lands. Stubbed to 2 for the PoC.
        currency_exponent=2,
        category=payload.category,
        submitted_by=payload.submitted_by,
        status=ApprovalStatus.pending,
    )

    # Normalise to base currency. Both the source (stubbed exponent 2) and INR
    # use 2 minor-unit decimals in the PoC, so minor * rate gives base minor;
    # Decimal + round-half-up keeps money exact. On an FX outage we persist the
    # expense with amount_base_minor NULL and flag it for a later retry.
    try:
        rate = fx.get_rate(payload.currency)
        base_minor = (Decimal(payload.amount_minor) * rate).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
        expense.amount_base_minor = int(base_minor)
        expense.fx_rate = str(rate)
        expense.fx_fetched_at = datetime.now(timezone.utc)
        expense.conversion_status = ConversionStatus.converted
    except fx.FxUnavailable:
        expense.amount_base_minor = None
        expense.conversion_status = ConversionStatus.fx_unavailable

    db.add(expense)
    db.commit()
    db.refresh(expense)
    return _masked_out(expense)


@router.get("", response_model=list[ExpenseOut])
def list_expenses(
    db: Session = Depends(get_db),
    status: ApprovalStatus | None = Query(
        default=None, description="Filter by approval status."
    ),
    category: str | None = Query(default=None, description="Filter by category."),
) -> list[ExpenseOut]:
    """List expenses, optionally filtered by approval ``status`` and ``category``.

    Descriptions are PII-redacted in the response as a read-side safety net.
    """
    stmt = select(Expense)
    if status is not None:
        stmt = stmt.where(Expense.status == status)
    if category is not None:
        stmt = stmt.where(Expense.category == category)
    return [_masked_out(expense) for expense in db.scalars(stmt.order_by(Expense.id))]


@router.get("/recent/{n}")
def recent_expenses(
    n: int = Path(..., ge=1, description="How many recent expenses to return."),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Return the ``n`` most recent expenses, newest first.

    ``items`` holds up to ``n`` expenses ordered by ``created_at`` descending
    (fewer if the table has fewer rows). ``latest`` is the upper-cased
    description of the single newest expense, or ``None`` when there are none.
    All descriptions are PII-redacted as a read-side safety net.
    """
    stmt = select(Expense).order_by(Expense.created_at.desc()).limit(n)
    items = [_masked_out(expense) for expense in db.scalars(stmt)]
    latest = items[0].description.upper() if items else None
    return {"latest": latest, "items": items}


@router.get("/{expense_id}", response_model=ExpenseOut)
def get_expense(expense_id: int, db: Session = Depends(get_db)) -> ExpenseOut:
    """Fetch a single expense by id, or ``404`` if it does not exist.

    The description is PII-redacted in the response as a read-side safety net.
    """
    return _masked_out(_get_expense_or_404(db, expense_id))


@router.post(
    "/{expense_id}/approve",
    response_model=ExpenseOut,
    dependencies=[Depends(require_api_key)],
)
def approve_expense(
    expense_id: int,
    payload: DecisionRequest | None = None,
    db: Session = Depends(get_db),
) -> Expense:
    """Approve a pending expense (requires ``X-API-Key``). ``409`` if already decided."""
    expense = _get_expense_or_404(db, expense_id)
    assert_pending(expense)
    expense.status = ApprovalStatus.approved
    expense.decision_reason = payload.reason if payload else None
    expense.decided_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(expense)
    return expense


@router.post(
    "/{expense_id}/reject",
    response_model=ExpenseOut,
    dependencies=[Depends(require_api_key)],
)
def reject_expense(
    expense_id: int,
    payload: DecisionRequest | None = None,
    db: Session = Depends(get_db),
) -> Expense:
    """Reject a pending expense (requires ``X-API-Key``). ``409`` if already decided."""
    expense = _get_expense_or_404(db, expense_id)
    assert_pending(expense)
    expense.status = ApprovalStatus.rejected
    expense.decision_reason = payload.reason if payload else None
    expense.decided_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(expense)
    return expense


@reports_router.get("/insights")
def spending_insights(db: Session = Depends(get_db)) -> dict[str, object]:
    """Return LLM-generated spending insights across all expenses.

    Loads every expense, reduces each to the fields the insight prompt uses
    (base-currency minor amount, category, approval status, and the free-text
    description), and delegates to ``generate_insight``. The raw ``description``
    is forwarded intentionally: ``generate_insight`` runs it through
    ``mask_expense`` to redact PII before the API call, and passes it inside the
    untrusted ``<expense_data>`` block. ``generate_insight`` degrades to a safe
    fallback object on any Anthropic API or network error.
    """
    expenses = db.scalars(select(Expense).order_by(Expense.id)).all()
    payload = [
        {
            "amount_base_minor": expense.amount_base_minor,
            "category": expense.category,
            "status": expense.status.value,
            "description": expense.description,
        }
        for expense in expenses
    ]
    return {"insight": generate_insight(payload)}


@router.get('/expenses/recent/{n}')
def recent_expenses(n: int, db: Session = Depends(get_db)):
    """Return the n most recent expenses. (Contains bugs on purpose.)"""
    rows = db.query(Expense).order_by(Expense.created_at.desc()).all()
    # BUG 1: off-by-one slice. BUG 2: assumes rows[0] exists.
    latest = rows[0].description.upper()
    return { 'latest': latest, 'items': rows[:n - 1] }
