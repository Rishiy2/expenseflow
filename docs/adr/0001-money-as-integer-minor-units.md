# 1. Money as integer minor units

- Status: Accepted
- Date: 2026-07-30

## Context

ExpenseFlow records monetary amounts (the original expense amount and its
normalised value in the base currency, INR) and performs arithmetic on them —
most importantly multiplying an amount by an FX rate to convert to INR.

Representing money as a binary floating-point number (`float`) is a well-known
source of error: values like `0.10` are not exactly representable, so additions
and multiplications accumulate drift, and equality checks become unreliable.
For a system whose entire purpose is to hold and convert amounts of money, that
is unacceptable — a rounding error in conversion or storage is a correctness bug,
not a cosmetic one.

We need a representation that is **exact**, **round-trips cleanly through the
database and JSON**, and makes the intended precision unambiguous.

## Decision

Store and transport all monetary amounts as **integer minor units** — the
smallest unit of the currency (paise for INR, cents for USD, etc.).

- `amount_minor` and `amount_base_minor` are integers; e.g. `4500` means ₹45.00.
- The database columns are `Integer`, with `CHECK (... >= 0)` constraints
  (`app/models.py`).
- The wire format (pydantic models in `app/schemas.py`) uses integers, validated
  as `> 0` on input.
- Conversion arithmetic uses `decimal.Decimal` with explicit `ROUND_HALF_UP` and
  `quantize` to produce the integer result — floats are never used for money
  (`app/routes.py`, `app/fx.py`; the FX rate itself is stored as a decimal
  string, not a float).
- Formatting into a human-readable major-unit figure (e.g. `₹45.00`) happens
  **only at the display edge** (the Streamlit UI divides by 100); the stored and
  transmitted value stays an integer.

A `currency_exponent` column records how many minor-unit decimals a currency has
(2 for USD, 0 for JPY), so the integer can be interpreted correctly. (It is
currently stubbed to `2` in the create path — see the `TODO(FX)` in
`routes.py` — but the column exists so the model is not hardcoded to 2.)

## Alternatives considered

1. **`float` (IEEE-754 double).** Simplest to write, but inexact for decimal
   fractions; arithmetic drifts and equality is unreliable. Rejected — it is the
   exact failure mode this decision exists to prevent.
2. **`decimal.Decimal` stored as the money type end-to-end.** Exact and
   ergonomic for arithmetic, but there is no native `Decimal` column in SQLite
   (it round-trips through text or float), and JSON has no decimal type, so it
   would serialise as a string or risk float coercion at the boundaries. We use
   `Decimal` *for the arithmetic* but not as the storage/transport type.
3. **String-encoded decimals (e.g. `"45.00"`).** Exact and JSON-safe, but every
   read must parse and every write must validate the format, and the DB can't do
   numeric comparisons/aggregations without casting. More moving parts than an
   integer for no additional correctness.

## Consequences

**Positive**

- Amounts are **exact**; no floating-point drift in storage or conversion.
- Integers round-trip losslessly through SQLite and JSON, and support native DB
  comparisons/aggregation and non-negative CHECK constraints.
- The unit is unambiguous at the boundary — an integer is obviously minor units,
  removing "is this rupees or paise?" ambiguity.

**Negative / trade-offs**

- Values must be **scaled by the currency's exponent** at the edges: callers and
  UIs multiply/divide by 100 (for 2-decimal currencies) to convert to/from
  major units. A missed conversion shows an amount 100× off.
- **Zero-decimal and 3-decimal currencies** (JPY, KWD) need the correct
  `currency_exponent`; the current stub of `2` is wrong for them. Correct
  multi-currency support requires wiring per-currency exponents through the
  create path (tracked by the `TODO(FX)`).
- Any code touching money must remember to use `Decimal` (not `float`) for
  intermediate arithmetic; this is a convention the codebase must keep enforcing
  in review.
