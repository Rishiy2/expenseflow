# ExpenseFlow — Handoff

Audience: engineers taking over the service, and whoever deploys and operates it.
For the user-facing setup and endpoint list, see the root `README.md`; this
document focuses on **how it works** and **what an operator needs to know**.

Status: proof of concept (`version = "0.1.0"`). Read the "Operational posture"
section before putting it in front of real traffic.

---

## 1. What it does

ExpenseFlow is a small expense **submission and approval** API. The journey:

1. **Submit** an expense (amount in its original currency, a category, who
   submitted it, a free-text description).
2. On write, the amount is **normalised to the base currency (INR)** using a live
   FX rate, and the description is **PII-masked**.
3. A reviewer **approves or rejects** the pending expense.
4. `GET /reports/insights` asks Claude to summarise all spending.

An optional Streamlit UI (`ui/app.py`) is a thin browser client over the same
HTTP API.

Design invariants (enforced in code, not just convention):

- **Money is integer minor units** (paise/cents), never float — see
  `docs/adr/0001-money-as-integer-minor-units.md`.
- **Base currency is INR.** Everything is converted to INR on write.
- **Descriptions are PII-masked** on write and again on read.
- **Writes require an API key; reads are open.**

---

## 2. How it works

### Request flow (create expense)

```
client ──POST /expenses (X-API-Key)──▶ FastAPI
   require_api_key (app/auth.py)  ── 401 if key missing/mismatched
   ExpenseCreate validation (app/schemas.py)  ── 422 on bad input
   mask_pii(description) (app/sanitize.py)
   fx.get_rate(currency) (app/fx.py) ──httpx──▶ FX_API_URL
        INR → rate 1 (no network)
        other → GET <FX_API_URL>/<CODE>, read rates.INR
        network/HTTP/parse error → FxUnavailable
   convert to INR paise (Decimal, ROUND_HALF_UP)
        on FxUnavailable: amount_base_minor = NULL, conversion_status = fx_unavailable
   INSERT via SQLAlchemy session (app/db.py)
   return ExpenseOut (description re-masked on the way out) ── 201
```

Approve/reject follow the same auth path, then `assert_pending` guards the state
machine: a second decision on an already-decided expense returns **409**.

### Modules

| File | Responsibility |
|------|----------------|
| `app/main.py` | Builds the FastAPI app, includes the routers, and on startup (`lifespan`) calls `init_db()`. |
| `app/db.py` | Engine, `SessionLocal`, declarative `Base`, `get_db` dependency, `init_db()`. Reads `DATABASE_URL`. |
| `app/models.py` | `Expense` ORM row + `ApprovalStatus` / `ConversionStatus` enums; DB-level CHECK constraints. |
| `app/schemas.py` | pydantic v2 request/response models (`ExpenseCreate`, `DecisionRequest`, `ExpenseOut`). |
| `app/routes.py` | All endpoints (expenses router + reports router). |
| `app/auth.py` | `require_api_key` — constant-time `X-API-Key` check against `API_KEY`. |
| `app/fx.py` | `get_rate(currency) -> Decimal`; raises `FxUnavailable` on any failure. |
| `app/insights.py` | `generate_insight(...)` — calls Claude, validates JSON shape, degrades to a safe fallback. |
| `app/sanitize.py` | PII masking for descriptions. |
| `ui/app.py` | Optional Streamlit front-end (separate process). |

### Data model

One table, `expenses`. Notable columns:

- `amount_minor` (int, `>= 0`) + `currency` (3 chars) — the original amount.
- `currency_exponent` (int) — minor-unit decimals for that currency (stubbed to
  `2` in the current create path; see the `TODO(FX)` in `routes.py`).
- `amount_base_minor` (int, nullable) — amount in **INR paise**; `NULL` until
  conversion succeeds. This nullability is *how an FX outage is tolerated*.
- `conversion_status` — `pending | converted | fx_unavailable | failed`.
- `status` (approval) — `pending | approved | rejected`.
- `fx_rate` (decimal string), `fx_fetched_at`, `decision_reason`, `decided_at`,
  `created_at`, `updated_at`.

Both status columns are stored as VARCHAR with DB-level `CHECK (... IN (...))`
constraints (`native_enum=False, create_constraint=True`), so an invalid value
cannot be written even outside the ORM. Amounts have non-negative CHECK
constraints. Timestamps are timezone-aware UTC.

### External dependencies (both degrade gracefully)

- **FX rate API** (`FX_API_URL`, default `https://open.er-api.com/v6/latest`) —
  called on writes of non-INR expenses, 5-second timeout. Failure → the expense
  is still created with `conversion_status = fx_unavailable`.
- **Anthropic API** (`api.anthropic.com`) — called only by
  `GET /reports/insights` (model `claude-sonnet-4-6`). Any API/network/parse
  failure returns a safe fallback object; the endpoint never 500s on the LLM.

---

## 3. Configuration

All configuration is environment variables, loaded from a `.env` file via
python-dotenv (`load_dotenv()` runs in `db.py`, `main.py`, and `insights.py`).

| Variable | Required | Default | Effect if missing/wrong |
|----------|----------|---------|-------------------------|
| `API_KEY` | for writes | *(unset)* | **Every write returns 401.** Reads still work. |
| `ANTHROPIC_API_KEY` | for insights | *(unset)* | `/reports/insights` returns the fallback object. |
| `DATABASE_URL` | no | `sqlite:///./expenseflow.db` | SQLAlchemy URL. Relative SQLite path is resolved against the process CWD. |
| `FX_API_URL` | no | `https://open.er-api.com/v6/latest` | Base URL for `<url>/<CURRENCY>`; must return `rates.INR`. |

> **Secret hygiene — real gotcha.** A trailing newline/carriage-return on a
> secret (common with CRLF pastes or `export KEY=$(cat file)` where the file has
> CRLF) breaks things. `insights.py` defensively `.strip()`s `ANTHROPIC_API_KEY`,
> but `API_KEY` is compared as-is: if the server's `API_KEY` has a stray `\r`,
> clients must send the identical value or every write 401s. Store secrets with
> **no trailing whitespace** (LF line endings).

---

## 4. Running

Development:

```bash
python -m uvicorn app.main:app --reload
```

- Serves on `http://127.0.0.1:8000`.
- On startup, `init_db()` runs `Base.metadata.create_all` — the SQLite file and
  all tables are created if absent (idempotent).
- Docs at `/docs`, `/redoc`, `/openapi.json`.

Tests:

```bash
python -m pytest -q
```

The suite uses a per-test in-memory SQLite DB and stubs FX/Claude, so it needs no
network, no real keys, and never touches `expenseflow.db`.

---

## 5. What a deployment engineer needs to know

### Process / serving

- Run under a production ASGI setup: `uvicorn app.main:app --host 0.0.0.0 --port
  8000` (behind a reverse proxy), or `gunicorn -k uvicorn.workers.UvicornWorker`.
  **Drop `--reload`** — it is dev-only.
- **No TLS, no rate limiting, no CORS config, no request size limits** are built
  in. Terminate TLS and apply rate limiting / WAF at the proxy.
- Default bind in the docs is loopback; expose deliberately via `--host`.

### Database & schema

- Default storage is a **single SQLite file** (`expenseflow.db`) in the working
  directory. Persist that path on a durable volume; back it up.
- **Schema is created with `create_all`, not migrations.** There is no Alembic.
  `create_all` only creates *missing* tables — it will **not** alter an existing
  table when a column/constraint changes. Any schema change to `models.py`
  requires a manual migration or a rebuilt DB. Plan for a migration tool before
  the schema evolves in production.
- **Concurrency:** SQLite is a single-writer store. Do **not** run multiple
  worker processes / replicas all writing to the same SQLite file — you will hit
  `database is locked` under contention. For real multi-instance deployment,
  point `DATABASE_URL` at Postgres/MySQL (the code already skips the
  SQLite-only `check_same_thread` arg for non-SQLite URLs; `create_all` works on
  any backend) and run migrations there.

### External egress

- Allow outbound HTTPS to the **FX host** (`open.er-api.com` by default) and
  **`api.anthropic.com`**. In a locked-down egress environment both calls fail
  *gracefully* (FX → `fx_unavailable`; insights → fallback), so the API stays up
  — but conversions and insights won't work until egress or a mirror is
  configured. `FX_API_URL` can be repointed at an internal rate mirror.

### Secrets

- Inject `API_KEY` and `ANTHROPIC_API_KEY` from your secret manager, not a
  committed `.env`. Enforce **no trailing whitespace** (see the gotcha above).
- `API_KEY` is a single shared key with a constant-time compare; there is no
  per-user auth, key rotation, or scoping. Rotating it is a redeploy with a new
  value (and updating every client).

### Health, observability, time

- No dedicated health endpoint. Use **`GET /expenses`** (open, no auth, returns
  200) as a liveness/readiness probe.
- Logging is stdlib `logging` (insights logs failures at WARNING/ERROR) plus
  Uvicorn access logs to stdout — no structured logging or metrics. Add your own
  if you need dashboards/alerts.
- All timestamps are UTC; run the host in UTC to avoid confusion.

### Security posture (PoC gaps to close before production)

- Reads are unauthenticated and unpaginated (`GET /expenses` returns the whole
  table).
- No rate limiting, no CORS allow-list, no audit log beyond `decision_reason`.
- Descriptions are PII-masked, but other fields (`submitted_by`, `category`) are
  stored raw.

### Known issues

- **Duplicate route:** `routes.py` has a second, buggy `recent_expenses` handler
  (documented as "Contains bugs on purpose") that registers an unintended route
  at `GET /expenses/expenses/recent/{n}` (doubled prefix) and assumes at least
  one row exists. Use `GET /expenses/recent/{n}`; consider removing the
  duplicate.

---

## 6. Where to look next

- Root `README.md` — setup, `.env`, full endpoint reference.
- `docs/adr/0001-money-as-integer-minor-units.md` — why money is integer minor
  units.
- `app/routes.py` — the source of truth for endpoints and status codes.
