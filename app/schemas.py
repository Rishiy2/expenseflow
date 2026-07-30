"""Pydantic v2 request and response models for ExpenseFlow.

Amounts cross the wire as integer minor units (paise / cents), never float,
matching how they are stored in the DB.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models import ApprovalStatus, ConversionStatus


class ExpenseCreate(BaseModel):
    """Payload for submitting a new expense."""

    description: str = Field(..., min_length=1, description="What the expense is for.")
    amount_minor: int = Field(
        ..., gt=0, description="Original amount in minor units (paise / cents)."
    )
    currency: str = Field(..., description="ISO-4217 3-letter currency code, e.g. USD.")
    category: str = Field(..., min_length=1, description="Expense category.")
    submitted_by: str = Field(..., min_length=1, description="Who submitted it.")

    @field_validator("currency")
    @classmethod
    def _currency_is_iso4217(cls, value: str) -> str:
        """Normalise to upper case and require exactly 3 ASCII letters."""
        code = value.strip().upper()
        if len(code) != 3 or not code.isalpha() or not code.isascii():
            raise ValueError("currency must be a 3-letter ISO-4217 code")
        return code


class DecisionRequest(BaseModel):
    """Optional note supplied when approving or rejecting an expense."""

    reason: str | None = Field(
        default=None, description="Why the decision was made (audit note)."
    )


class ExpenseOut(BaseModel):
    """Full expense representation returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    description: str
    amount_minor: int
    currency: str
    category: str
    submitted_by: str
    amount_base_minor: int | None
    status: ApprovalStatus
    conversion_status: ConversionStatus
    created_at: datetime
