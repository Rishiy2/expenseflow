"""SQLAlchemy ORM models for ExpenseFlow.

A single ``expenses`` table backs the whole app. Money is stored as integer
minor units (paise / cents), never float. Two orthogonal status columns track
the conversion lifecycle and the approval lifecycle independently.
"""

from __future__ import annotations

import enum
from datetime import datetime, timezone

from sqlalchemy import CheckConstraint, DateTime, Enum, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def _now() -> datetime:
    """Return the current UTC time (timezone-aware)."""
    return datetime.now(timezone.utc)


class ConversionStatus(str, enum.Enum):
    """FX-conversion lifecycle of an expense.

    ``pending``        – not yet converted, retryable.
    ``converted``      – a real rate was applied; ``amount_base_minor`` is set.
    ``fx_unavailable`` – the rate API was unreachable at submit time; retryable,
                         ``amount_base_minor`` is left NULL until a later retry.
    ``failed``         – permanent problem (e.g. unsupported currency); not retried.
    """

    pending = "pending"
    converted = "converted"
    fx_unavailable = "fx_unavailable"
    failed = "failed"


class ApprovalStatus(str, enum.Enum):
    """Approval lifecycle of an expense: pending → approved | rejected."""

    pending = "pending"
    approved = "approved"
    rejected = "rejected"


class Expense(Base):
    """A single submitted expense and its conversion / approval state."""

    __tablename__ = "expenses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # What the expense is for.
    description: Mapped[str] = mapped_column(String, nullable=False)
    # Free-text category (e.g. "meals", "travel") and who submitted it.
    category: Mapped[str] = mapped_column(String, nullable=False)
    submitted_by: Mapped[str] = mapped_column(String, nullable=False)

    # Original amount in minor units (paise / cents) — never a float.
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    # ISO-4217 currency of ``amount_minor`` (e.g. "USD", "INR").
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    # Minor-unit decimals for that currency (2 for USD, 0 for JPY). Prevents
    # mis-scaling when converting to the base currency.
    currency_exponent: Mapped[int] = mapped_column(Integer, nullable=False)

    # Normalised amount in INR paise. NULL until conversion succeeds — this
    # nullability is how an FX outage at submit time is tolerated.
    amount_base_minor: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Rate (currency → INR) actually used, stored as a decimal string to avoid
    # float drift. NULL until converted.
    fx_rate: Mapped[str | None] = mapped_column(String, nullable=True)
    # When the FX rate was fetched.
    fx_fetched_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # Conversion lifecycle. Rendered as VARCHAR + CHECK (native_enum=False), so
    # only the three allowed values can ever be stored.
    conversion_status: Mapped[ConversionStatus] = mapped_column(
        Enum(
            ConversionStatus,
            native_enum=False,
            create_constraint=True,
            name="ck_conversion_status",
        ),
        nullable=False,
        default=ConversionStatus.pending,
    )

    # Approval lifecycle: pending / approved / rejected. Same CHECK treatment —
    # create_constraint=True emits a DB-level CHECK (status IN (...)) so an
    # invalid value can never be stored, on top of the ORM enum validation.
    status: Mapped[ApprovalStatus] = mapped_column(
        Enum(
            ApprovalStatus,
            native_enum=False,
            create_constraint=True,
            name="ck_approval_status",
        ),
        nullable=False,
        default=ApprovalStatus.pending,
    )

    # Optional note supplied on approve/reject, and when the decision was made.
    decision_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_now, onupdate=_now
    )

    # Defence in depth: amounts are minor units and must never be negative.
    __table_args__ = (
        CheckConstraint("amount_minor >= 0", name="ck_amount_minor_non_negative"),
        CheckConstraint(
            "amount_base_minor IS NULL OR amount_base_minor >= 0",
            name="ck_amount_base_minor_non_negative",
        ),
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"<Expense id={self.id} {self.amount_minor} {self.currency} "
            f"status={self.status.value} conversion={self.conversion_status.value}>"
        )
