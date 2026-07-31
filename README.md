# ExpenseFlow API

A small expense **submission and approval** API. It is a proof of concept, not a
production service.

One user journey: **submit** an expense, have it **converted** to the base
currency (INR), then **approve or reject** it. A companion `/reports/insights`
endpoint asks Claude to summarise spending, and an optional Streamlit UI
(`ui/app.py`) drives the API from a browser.

Key design points, enforced in the code:

- **Money is stored as integer minor units** (paise / cents) — never a float.
- **Base currency is INR.** Every amount is normalised to INR on write using a
  live FX rate; if the rate service is unreachable the expense is still stored
  and flagged for a later retry.
- **Free-text descriptions are PII-masked** on both write and read
  (`app/sanitize.py`).
- **Write endpoints require an API key**; read endpoints are open.

## Stack

- **Python** 3.10+ (the project targets 3.12; the checked-in `.venv` runs 3.10)
- **FastAPI** + **Uvicorn** — HTTP API and ASGI server
- **SQLAlchemy 2.x** ORM on **SQLite** (file `expenseflow.db`)
- **httpx** — the external FX-rate call
- **pydantic v2** — request/response models
- **anthropic** — LLM spending insights (`claude-sonnet-4-6`)
- **python-dotenv** — configuration from a `.env` file
- **pytest** — tests
- **streamlit** — optional browser UI (`ui/app.py`)

## Project layout

```
app/
  main.py      FastAPI app; creates tables on startup, includes the routers
  db.py        engine, session factory, Base, get_db dependency, init_db
  models.py    Expense ORM model + ApprovalStatus / ConversionStatus enums
  schemas.py   pydantic request/response models
  routes.py    all HTTP endpoints
  auth.py      X-API-Key check for write endpoints
  fx.py        FX rate lookup (currency -> INR)
  insights.py  LLM spending insights
  sanitize.py  PII masking
ui/
  app.py       optional Streamlit front-end
tests/
  test_api.py  API tests via FastAPI's TestClient
```

## Prerequisites

- Python 3.10 or newer on `PATH` (`py --version` / `python --version`)
- No `requirements.txt` ships with the project yet — the setup below installs
  the dependencies explicitly.

## Setup on Windows (virtualenv + install)

From the project root in **PowerShell**:

```powershell
# 1. Create the virtual environment
py -m venv .venv

# 2. Activate it (PowerShell)
.\.venv\Scripts\Activate.ps1
#   Command Prompt (cmd.exe) instead: .\.venv\Scripts\activate.bat
#   If PowerShell blocks the script, allow it for this session first:
#   Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned

# 3. Upgrade pip, then install the dependencies
python -m pip install --upgrade pip
python -m pip install fastapi uvicorn "SQLAlchemy>=2" httpx "pydantic>=2" python-dotenv anthropic pytest

# 4. (Optional) install Streamlit if you want the browser UI
python -m pip install streamlit
```

Versions this project has been run against: `fastapi 0.140.7`, `uvicorn 0.51.0`,
`SQLAlchemy 2.0.51`, `httpx 0.28.1`, `pydantic 2.13.4`, `python-dotenv 1.2.2`,
`anthropic 0.120.2`, `pytest 9.1.1`, `streamlit 1.60.0`. To pin them, save the
list into a `requirements.txt` and `pip install -r requirements.txt`.

> The same steps work on macOS/Linux — only activation differs
> (`source .venv/bin/activate`).

## Configure `.env`

Configuration is read from environment variables via python-dotenv (loaded from
a `.env` file in the project root). Create `.env`:

```dotenv
# Required to use the write endpoints (create / approve / reject).
# The client must send this exact value in the X-API-Key header.
API_KEY=choose-a-strong-secret

# Required only for GET /reports/insights (the Claude call).
# Without it, insights degrade to a safe fallback instead of failing.
ANTHROPIC_API_KEY=sk-ant-...

# Optional. Defaults shown.
DATABASE_URL=sqlite:///./expenseflow.db
FX_API_URL=https://open.er-api.com/v6/latest
```

| Variable            | Required           | Default                        | Used by | Effect |
|---------------------|--------------------|--------------------------------|---------|--------|
| `API_KEY`           | for writes         | *(unset)*                      | `app/auth.py` | The expected `X-API-Key`. **If unset, every write is refused with 401.** |
| `ANTHROPIC_API_KEY` | for insights       | *(unset)*                      | `app/insights.py` | Auth for the Claude call. If unset/invalid, `/reports/insights` returns the fallback object. |
| `DATABASE_URL`      | no                 | `sqlite:///./expenseflow.db`   | `app/db.py` | SQLAlchemy connection URL. |
| `FX_API_URL`        | no                 | `https://open.er-api.com/v6/latest` | `app/fx.py` | Base URL for the rate lookup; the app requests `<FX_API_URL>/<CURRENCY>` and reads `rates.INR`. |

> Never commit real secrets. `.env` is for local configuration only.

## Run the server

```powershell
python -m uvicorn app.main:app --reload
```

- Serves on `http://127.0.0.1:8000`.
- On startup the app **creates all tables** (the SQLite file `expenseflow.db` is
  created automatically on first run).
- Interactive docs: `http://127.0.0.1:8000/docs` (Swagger UI) and
  `http://127.0.0.1:8000/redoc`; the raw schema is at `/openapi.json`.

Optional Streamlit UI (in a second terminal, with the venv activated and the API
running):

```powershell
streamlit run ui/app.py
```

The UI reads `API_BASE` (default `http://127.0.0.1:8000`) and the same `API_KEY`
from the environment; it never prompts for the key.

## Run the tests

```powershell
python -m pytest -q
```

The suite (`tests/test_api.py`) exercises the API through FastAPI's `TestClient`
against a fresh in-memory SQLite database per test, so it never touches
`expenseflow.db` and needs no live FX or Claude access (both are stubbed /
monkeypatched). It sets its own `API_KEY` internally.

## Endpoint reference

Base URL: `http://127.0.0.1:8000`

**Authentication.** Write endpoints (create, approve, reject) require the header
`X-API-Key: <API_KEY>`. A missing, empty, or mismatched key — or an unset
server-side `API_KEY` — returns **401 Unauthorized**. Read endpoints need no
auth.

**Money.** `amount_minor` and `amount_base_minor` are integer **minor units**
(e.g. `4500` = ₹45.00). `amount_base_minor` is the amount normalised to INR and
is `null` until conversion succeeds.

### `POST /expenses` — create an expense  *(auth)*

Request body (`ExpenseCreate`):

| Field          | Type   | Rules |
|----------------|--------|-------|
| `description`  | string | non-empty |
| `amount_minor` | int    | > 0, minor units of `currency` |
| `currency`     | string | exactly 3 ASCII letters (ISO-4217); normalised to upper case |
| `category`     | string | non-empty |
| `submitted_by` | string | non-empty |

```jsonc
// 201 Created — ExpenseOut
{
  "id": 1,
  "description": "Team lunch",
  "amount_minor": 4500,
  "currency": "INR",
  "category": "Meals",
  "submitted_by": "Rishi",
  "amount_base_minor": 4500,
  "status": "pending",
  "conversion_status": "converted",
  "created_at": "2026-07-30T12:34:56.000000Z"
}
```

Behaviour: the description is PII-masked before storage; the amount is converted
to INR via the FX service. If the rate service is unreachable the expense is
still created with `amount_base_minor: null` and
`conversion_status: "fx_unavailable"` for a later retry. Submitting `currency:
"INR"` needs no network call (rate = 1). Errors: `401` (bad/missing key), `422`
(validation).

### `GET /expenses` — list expenses

Optional query parameters:

- `status` — filter by approval status: `pending` | `approved` | `rejected`
- `category` — filter by exact category string

Returns a JSON array of `ExpenseOut`, ordered by `id`. Descriptions are
PII-masked.

### `GET /expenses/recent/{n}` — the n most recent expenses

`n` must be `>= 1`. Returns the newest-first expenses (up to `n`):

```jsonc
{
  "latest": "TEAM LUNCH",              // upper-cased description of the newest, or null if none
  "items": [ /* up to n ExpenseOut */ ]
}
```

### `GET /expenses/{expense_id}` — fetch one expense

Returns a single `ExpenseOut`, or **404 Not Found** if the id does not exist.

### `POST /expenses/{expense_id}/approve` — approve  *(auth)*

Optional request body (`DecisionRequest`): `{ "reason": "<audit note>" }`
(`reason` may be omitted or `null`). Transitions the expense to
`status: "approved"` and returns the updated `ExpenseOut`.

- **404** if the expense does not exist.
- **409 Conflict** if it has already been decided (approved or rejected) — a
  prior decision is never silently overwritten.

### `POST /expenses/{expense_id}/reject` — reject  *(auth)*

Same contract as approve, but transitions to `status: "rejected"`. Same `404` /
`409` behaviour.

### `GET /reports/insights` — LLM spending insights

Summarises all expenses via Claude. No auth. Descriptions are PII-masked before
being sent to the model.

```jsonc
{
  "insight": {
    "summary": "One-sentence overview of the spending.",
    "bullets": ["insight one", "insight two", "insight three"]
  }
}
```

On any Claude API, network, or parsing failure (including a missing
`ANTHROPIC_API_KEY`) the endpoint **does not error** — it returns a safe fallback
object: `{"insight": {"summary": "Insights are unavailable right now. Please try
again later.", "bullets": []}}`. With no expenses yet, `summary` is
`"No expenses to analyse yet."` and `bullets` is `[]`.

### Response model — `ExpenseOut`

| Field               | Type          | Notes |
|---------------------|---------------|-------|
| `id`                | int           | |
| `description`       | string        | PII-masked |
| `amount_minor`      | int           | original amount, minor units |
| `currency`          | string        | ISO-4217 code |
| `category`          | string        | |
| `submitted_by`      | string        | |
| `amount_base_minor` | int \| null   | amount in INR paise; `null` until converted |
| `status`            | string        | `pending` \| `approved` \| `rejected` |
| `conversion_status` | string        | `pending` \| `converted` \| `fx_unavailable` \| `failed` |
| `created_at`        | string (ISO)  | UTC timestamp |

> **Known issue:** `routes.py` contains a duplicated `recent_expenses` handler
> (marked "Contains bugs on purpose") that registers a second, unintended route
> at `GET /expenses/expenses/recent/{n}` (note the doubled `/expenses` prefix).
> It is not a real endpoint — use `GET /expenses/recent/{n}` above.

## Notes and conventions

- SQLite is used for the PoC; do not edit `expenseflow.db`, `.git`, or `.venv`
  directly.
- Amounts are always integer minor units on the wire and in the database; the
  Streamlit UI divides by 100 only for display.
- `currency_exponent` is stored per expense but stubbed to `2` in the current
  create path (see the `TODO(FX)` in `app/routes.py`), so INR↔source conversion
  assumes a 2-decimal exponent.
