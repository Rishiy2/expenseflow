# ExpenseFlow — Architecture

A small expense submission and approval API (PoC, not production). One user journey:
**submit an expense → convert it to base currency (INR) → approve or reject.**

The design is shaped by two failure modes that must not corrupt data:

1. **The FX API is down when an expense is submitted** — we must still capture the expense without inventing a base amount.
2. **An already-decided expense gets approved again** — the API must refuse illegal state transitions.

The core decision: **decouple capture from conversion, and model approval as a guarded state machine.** An expense is always recorded; the INR base amount is filled in only when a real rate is available; and a decision can be made only once, and only on a fully-converted expense.

---

## 1. SQLite schema — `expenses` table

| Column | Type | Null | Why it exists |
|---|---|---|---|
| `id` | INTEGER PK AUTOINCREMENT | no | Surrogate key. |
| `description` | TEXT | no | What the expense is for. |
| `amount_minor` | INTEGER | no | **Original** amount in minor units (money rule: never float). |
| `currency` | TEXT (3, ISO-4217) | no | Currency of `amount_minor` (e.g. `USD`). |
| `currency_exponent` | INTEGER | no | Minor-unit decimals for that currency (2 for USD, **0 for JPY**). Prevents mis-scaling. |
| `amount_base_minor` | INTEGER | **yes** | Normalised amount in **INR paise**. `NULL` until conversion succeeds — this nullability is how the FX-outage case is handled. |
| `fx_rate` | TEXT (decimal string) | yes | Rate (currency→INR) actually used, stored as a decimal string to avoid float drift. `NULL` until converted. Audit / reproducibility. |
| `fx_fetched_at` | DATETIME | yes | When the rate was fetched. |
| `conversion_status` | TEXT enum | no | `PENDING` (not yet converted / transient FX outage, retryable) / `CONVERTED` / `FAILED` (permanent, e.g. unsupported currency — not auto-retried). Default `PENDING`. |
| `status` | TEXT enum | no | Approval state: `PENDING` / `APPROVED` / `REJECTED`. Default `PENDING`. |
| `decision_reason` | TEXT | yes | Optional note supplied on approve/reject. |
| `decided_at` | DATETIME | yes | When the approval decision was made (audit). |
| `created_at` | DATETIME | no | Insert timestamp. |
| `updated_at` | DATETIME | no | Last-modified timestamp. |

Notes:
- SQLite has no native enum → use SQLAlchemy `Enum` (renders as `VARCHAR` + `CHECK`).
- Two independent status columns on purpose: **conversion** and **approval** are orthogonal lifecycles.
- Conversion math uses `Decimal`, never `float`:
  `amount_base_minor = round_half_up(amount_minor / 10**currency_exponent * fx_rate * 100)`.

---

## 2. Endpoints

| Method | Path | Request body | Success response | Errors |
|---|---|---|---|---|
| `POST` | `/expenses` | `{description, amount_minor, currency}` | `201` full `ExpenseOut` | `422` bad currency/amount |
| `GET` | `/expenses/{id}` | — | `200` `ExpenseOut` | `404` |
| `GET` | `/expenses` | query: `?status=` (optional) | `200` `[ExpenseOut]` | — |
| `POST` | `/expenses/{id}/convert` | — | `200` `ExpenseOut` (now `CONVERTED`) | `404`; `409` if already converted; `502` if FX still unreachable |
| `POST` | `/expenses/{id}/approve` | `{reason?}` | `200` `ExpenseOut` (`APPROVED`) | `404`; `409` if not `PENDING`; `409` if not yet `CONVERTED` |
| `POST` | `/expenses/{id}/reject` | `{reason}` | `200` `ExpenseOut` (`REJECTED`) | `404`; `409` if not `PENDING` |

**Submit behaviour (the key bit):** `POST /expenses` attempts conversion inline. On success →
`conversion_status=CONVERTED`, base amount filled. On FX failure/timeout → **still `201`**, with
`conversion_status=PENDING` and `amount_base_minor=null`. The endpoint never returns 5xx just because
FX is down; the expense is captured either way. `ExpenseOut` exposes both statuses so a client can see
"recorded but not yet converted."

---

## 3. File layout

Follows the `CLAUDE.md` layout, plus **one addition: `app/fx.py`** (needed to make the "FX down" case
testable without hitting the network). This adds a new file but **no new third-party dependency** —
`httpx` is already in the stack.

- `app/main.py` — `load_dotenv()`, create the FastAPI app, include the router, `init_db()` on startup.
- `app/db.py` — engine (SQLite file `expenseflow.db`), `SessionLocal`, `Base`, `get_db` dependency, `init_db()`.
- `app/models.py` — SQLAlchemy `Expense` model + `ApprovalStatus` / `ConversionStatus` enums.
- `app/schemas.py` — pydantic v2 models: `ExpenseCreate`, `DecisionRequest`, `ExpenseOut`.
- `app/routes.py` — the 6 endpoints; houses the two guard helpers (`convert_expense`, `assert_pending`).
- `app/fx.py` — `FxProvider` protocol + `HttpxFxProvider` (live, via `httpx`) + `FakeFxProvider` (tests). Injected as a FastAPI dependency so tests can simulate an outage. FX base URL/key read from env via dotenv.
- `tests/test_expenses.py` — happy path + both edge cases.

---

## 4. Edge-case decisions

**A. FX API down / times out at submit.**
Capture and conversion are separate lifecycles. On submit we *try* to convert; on a **transient failure
(timeout / 5xx / network error)** we persist `amount_base_minor=NULL`, `conversion_status=PENDING`, and
return `201`. The expense is never lost to a third-party outage. `POST /expenses/{id}/convert` retries
later and, on success, fills `amount_base_minor` + `fx_rate` + `fx_fetched_at` and flips to `CONVERTED`.
A **permanent** problem (e.g. a currency the provider doesn't support) sets `conversion_status=FAILED`
and is not auto-retried. **Approval is blocked while `conversion_status != CONVERTED`** (approve returns
`409`), so nothing is ever approved with an unknown INR amount.

**B. Double approval / illegal transition.**
`status` is a guarded state machine — only `PENDING → APPROVED` and `PENDING → REJECTED` are legal.
Approving an already-`APPROVED` (or `REJECTED`) expense returns **`409 Conflict`**, not a silent second
write, preserving the original `decided_at` / `decision_reason`. This makes the decision endpoints safe
to retry. The guard (`assert_pending`) runs in `routes.py` before any mutation.

**C. Money scaling & rounding drift.**
All money is integer minor units; conversion uses `Decimal` with explicit round-half-up, never `float`.
`currency_exponent` is stored per row so a `JPY` (0-decimal) amount isn't silently treated as 2-decimal
— a classic mis-scale-by-100 bug. `fx_rate` is persisted as a decimal string for reproducible audit.
