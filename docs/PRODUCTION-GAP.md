# ExpenseFlow — Production Gap Analysis

Audit of the current PoC (`version 0.1.0`) against a production bar for a service
holding financial and personal expense data. Each area states the **gap**, a
**classification**, and a **rough effort estimate**.

- **Blocking** = must be fixed before real users / real data in production.
- **Deferrable** = real gap, acceptable to ship a first production cut without it,
  schedule as fast-follow.

Effort (one engineer, rough): **S** ≈ hours–1 day · **M** ≈ 2–4 days ·
**L** ≈ 1–2 weeks.

Date: 2026-07-31.

## Summary

| # | Area | Classification | Effort |
|---|------|----------------|--------|
| 1 | Authentication & key rotation | **Blocking** | M–L |
| 2 | Input validation | Mostly Deferrable (pagination = Blocking) | S–M |
| 3 | Rate limiting | **Blocking** | S–M |
| 4 | Observability & logging | **Blocking** | M |
| 5 | Error handling | Deferrable | S |
| 6 | DB migrations & pooling | **Blocking** | M |
| 7 | Secrets management | **Blocking** (ops) | S |
| 8 | Tests & coverage | **Blocking** (CI + security/money paths) | M |
| 9 | Deployment & health checks | **Blocking** | S–M |
| 10 | Data privacy for expense data | **Blocking** | M–L |

---

## 1. Authentication & key rotation

**Gap.** `app/auth.py` uses a **single shared static `API_KEY`** compared with
`hmac.compare_digest`. There is no per-user/per-service identity, no token
expiry, and no rotation mechanism — rotating the key is a redeploy plus updating
every client simultaneously (no dual-key overlap window). **Read endpoints have
no auth at all**, so any unauthenticated caller can list every expense
(`GET /expenses` returns the whole table). No login, no sessions, no scopes.

**Classification: Blocking.** Unauthenticated reads of financial/PII data and a
non-rotatable shared secret are not acceptable for production.

**Effort: M–L.** M for the pragmatic minimum — gate reads behind the key and
support **two concurrent valid keys** (current + next) to enable zero-downtime
rotation. L for a real identity layer (per-principal keys or OAuth/JWT with
scopes and an audit trail of who did what).

## 2. Input validation

**Gap.** pydantic v2 (`app/schemas.py`) covers the basics: `amount_minor > 0`,
`currency` = exactly 3 ASCII letters (upper-cased), non-empty `description` /
`category` / `submitted_by`. Missing: **no max length** on any string field
(unbounded `description`/`category`/`submitted_by` → storage abuse / oversized
rows), **no upper bound** on `amount_minor`, currency is shape-checked but **not
validated against a real ISO-4217 set**, and **`GET /expenses` is unpaginated**
(returns the entire table).

**Classification: mostly Deferrable; pagination is Blocking.** The unpaginated
list is both a correctness and a DoS concern at scale; length caps and an amount
ceiling are cheap hardening.

**Effort: S–M.** S to add `max_length` constraints, an `amount_minor` ceiling,
and `limit`/`offset` (or cursor) pagination; +M if you validate currency against
a maintained ISO-4217 list.

## 3. Rate limiting

**Gap.** None anywhere — no per-IP or per-key throttling. Three concrete risks:
brute-force against the shared `API_KEY`, request floods against the unpaginated
read endpoints, and **cost-amplification via `GET /reports/insights`**, which
makes a paid Claude call per request with no cap.

**Classification: Blocking** for any internet-facing deployment.

**Effort: S–M.** S if you enforce it at the reverse proxy / API gateway.
M for in-app limiting (e.g. `slowapi`) with a shared store, plus a tighter,
separate budget on `/reports/insights`.

## 4. Observability & logging

**Gap.** No logging configuration (`grep` finds no `basicConfig`/`dictConfig`);
only `app/insights.py` logs, via the stdlib logger, and Uvicorn's access log goes
to stdout. There are **no request IDs, no structured (JSON) logs, no metrics
(latency/error-rate/throughput), no tracing, and no error aggregation**. In
production you would be operating blind and unable to correlate a user report to
a request.

**Classification: Blocking.**

**Effort: M.** Structured logging with a per-request correlation ID (middleware),
export metrics (e.g. Prometheus/OpenTelemetry), and wire errors to an aggregator
(e.g. Sentry).

## 5. Error handling

**Gap.** The domain paths are handled well: `401`/`404`/`409`/`422` are explicit,
and the two external calls **degrade gracefully** (FX failure →
`conversion_status = fx_unavailable`; Claude failure → fallback object). Gaps:
**no global exception handler**, so an unexpected error surfaces as FastAPI's
default 500 with no consistent error envelope and no guaranteed
stack-trace suppression; DB/commit failures are not caught or retried; there is
no standard machine-readable error schema across endpoints.

**Classification: Deferrable.** The happy path and external-dependency failures
are sound; the missing global handler is low-risk to add.

**Effort: S.** Add an exception-handler + a uniform error response model, and
confirm tracebacks never reach clients.

## 6. Database migrations & pooling

**Gap.** Schema is created with `Base.metadata.create_all` at startup
(`app/db.py` / `init_db`) — **no Alembic, no migrations**. `create_all` only
creates *missing* tables; it will **not alter an existing table** when a column
or constraint changes, so any schema evolution needs a manual migration or a
rebuilt DB. Storage defaults to a **single SQLite file** (single-writer — unsafe
for multiple worker processes/replicas). `create_engine` sets **no pool config**
and **no `pool_pre_ping`**, so a move to Postgres would run on untuned defaults
with no stale-connection detection.

**Classification: Blocking.** Schema evolution and multi-instance durability are
prerequisites for production.

**Effort: M.** Introduce Alembic (baseline + migration workflow), move the
default `DATABASE_URL` to a server DB (Postgres), and set pool size / overflow /
`pool_pre_ping`.

## 7. Secrets management

**Gap.** Secrets are read from environment via python-dotenv. Risks: a real
`.env` can be **accidentally committed**; there is **no secret-manager
integration**; and the observed **trailing-whitespace/CRLF hazard** (a stray
`\r` on `API_KEY` breaks auth — `insights.py` strips `ANTHROPIC_API_KEY` but
`API_KEY` is compared raw). No key rotation (see #1).

**Classification: Blocking** — but primarily a deployment/process fix, not a code
rewrite.

**Effort: S.** Inject secrets from a manager (Vault/AWS/GCP Secrets Manager),
ensure `.env` is git-ignored and never shipped, add a startup check that rejects
whitespace-contaminated keys, and normalise (`.strip()`) `API_KEY` on read.

## 8. Tests & coverage

**Gap.** `tests/test_api.py` has **7 integration tests** through FastAPI's
`TestClient` against an in-memory DB — a good foundation. But there is **no
coverage measurement, no CI** (no `.github`, no pipeline), and **no unit tests**
for the highest-risk logic: money conversion rounding (`Decimal`/`ROUND_HALF_UP`),
FX-failure branches, `auth` edge cases (missing/empty/whitespace key), and the
`sanitize.py` PII regexes (which are best-effort and easy to regress).

**Classification: Blocking** — specifically a CI gate plus tests over the
money and security-sensitive paths.

**Effort: M.** Add unit tests for conversion, FX degradation, auth, and PII
masking; wire `pytest` + coverage into CI with a threshold and a lint/type gate.

## 9. Deployment & health checks

**Gap.** No **Dockerfile / compose**, no process-manager or gunicorn config, no
`requirements.txt`/lockfile (dependencies are installed ad hoc), and **no health
endpoint** — `GET /expenses` is the only liveness signal, and it is
unauthenticated and hits the DB. The documented run command uses **`--reload`**
(dev-only). No readiness vs liveness distinction, no graceful-shutdown notes.

**Classification: Blocking.**

**Effort: S–M.** Add a pinned `requirements.txt`/lockfile, a Dockerfile, a
dedicated `GET /health` (and a readiness check that verifies DB connectivity),
and a production run command (`uvicorn`/`gunicorn` workers, no `--reload`).

## 10. Data privacy for expense data

**Gap.** PII masking (`app/sanitize.py`) is **regex-based, best-effort, and
applied to `description` only** — its own docstring says it is "not a guarantee."
`submitted_by`, `category`, `currency`, and the raw amounts are stored in the
clear. There is **no encryption at rest** (plain SQLite file), **no access
control on reads** (anyone can retrieve all expenses — see #1), **no data
retention or deletion (right-to-erasure) mechanism**, and **no access/audit log**
of who read what. For financial + personal data this is the highest-exposure
area.

**Classification: Blocking.**

**Effort: M–L.** M to add access control on reads, encryption at rest (DB-level
or disk-level), and an access/audit log. +L for a retention/erasure workflow and
a proper data-classification review (what is PII, retention windows, deletion
guarantees) if a regime like GDPR/DPDP applies.

---

## Recommended sequencing

1. **Close the exposure first (Blocking):** authenticate reads + key rotation
   (#1), rate limiting (#3), don't-commit-secrets + injection (#7), a real DB
   with migrations (#6), and access control/encryption for expense data (#10).
2. **Make it operable (Blocking):** observability (#4), deployment + health
   checks (#9), and a CI gate covering the money/security paths (#8).
3. **Harden (fast-follow):** pagination + length/amount caps (#2), a global error
   handler and uniform error envelope (#5).

> Note: several items reinforce each other — unauthenticated reads (#1) are also
> the core of the data-privacy gap (#10) and the rate-limiting/cost risk (#3).
> Fixing authentication first shrinks the others.
