"""Streamlit front-end for the ExpenseFlow API.

A thin UI over the FastAPI backend, talking to it over HTTP with ``httpx``. It
offers three things: a form to submit a new expense, a table of existing
expenses, and a button that fetches LLM spending insights. The API base URL is
read from the ``API_BASE`` environment variable (default
``http://127.0.0.1:8000``); the write API key is read from ``API_KEY`` (the same
variable the server uses). Both are loaded from a ``.env`` file via python-dotenv,
matching the rest of the project — the key is never entered in the UI.

Money crosses the wire as integer minor units. Amounts are entered here in major
units (e.g. ``45.00``) and converted with ``Decimal`` to avoid float rounding;
the PoC assumes a 2-decimal exponent for every currency, mirroring the stub in
``app/routes.py``.

Run with:  streamlit run ui/app.py
"""

from __future__ import annotations

import os
from decimal import ROUND_HALF_UP, Decimal

import httpx
import streamlit as st
from dotenv import load_dotenv

load_dotenv()

DEFAULT_API_BASE = "http://127.0.0.1:8000"
API_BASE = os.getenv("API_BASE", DEFAULT_API_BASE).rstrip("/")
# Write-endpoint credential (X-API-Key), read from the environment / .env — never
# entered in the UI. ``.strip()`` drops any stray CR/newline from a CRLF paste.
API_KEY = (os.getenv("API_KEY") or "").strip()
TIMEOUT_SECONDS = 10.0
# The PoC treats every currency as having a 2-decimal minor unit (see the
# stubbed ``currency_exponent`` in app/routes.py), so major<->minor is x100.
MINOR_UNITS_PER_MAJOR = 100


def to_minor_units(amount_major: float) -> int:
    """Convert a major-unit amount (e.g. 45.00) to integer minor units (4500)."""
    scaled = Decimal(str(amount_major)) * MINOR_UNITS_PER_MAJOR
    return int(scaled.to_integral_value(rounding=ROUND_HALF_UP))


def format_rupees(amount_minor: int | None) -> str:
    """Format integer minor units (paise) as a rupee string, e.g. ``₹1,234.56``.

    Display-only: the amount is stored and sent as integer minor units; this
    just divides by 100 for a human-readable two-decimal rupee figure.
    """
    if amount_minor is None:
        return "—"
    return f"₹{amount_minor / MINOR_UNITS_PER_MAJOR:,.2f}"


def format_amount(amount_minor: int | None, currency: str | None) -> str:
    """Format an original amount in its own currency (``₹`` for INR, else a code)."""
    if amount_minor is None:
        return "—"
    major = f"{amount_minor / MINOR_UNITS_PER_MAJOR:,.2f}"
    code = (currency or "").upper()
    return f"₹{major}" if code == "INR" else f"{major} {code}".strip()


_STATUS_LABELS = {
    "pending": "🟡 Pending",
    "approved": "🟢 Approved",
    "rejected": "🔴 Rejected",
}


def format_status(status: object) -> str:
    """Turn a raw approval-status value into a clear, labelled string."""
    if not status:
        return "—"
    return _STATUS_LABELS.get(str(status).lower(), str(status).title())


def report_error(exc: Exception) -> None:
    """Show a friendly ``st.error`` for an httpx failure instead of a traceback."""
    if isinstance(exc, httpx.HTTPStatusError):
        try:
            detail: object = exc.response.json().get("detail", exc.response.text)
        except ValueError:
            detail = exc.response.text
        st.error(f"The API responded with {exc.response.status_code}: {detail}")
    else:  # httpx.RequestError — connection refused, DNS, timeout, etc.
        st.error(
            f"Couldn't reach the ExpenseFlow API at {API_BASE}. "
            "Is the server running? Start it with "
            "`python -m uvicorn app.main:app --reload`, or point API_BASE at it."
        )


def post_expense(payload: dict[str, object], api_key: str | None) -> dict[str, object]:
    """POST a new expense and return the created record (raises on HTTP error)."""
    headers = {"X-API-Key": api_key} if api_key else {}
    with httpx.Client(base_url=API_BASE, timeout=TIMEOUT_SECONDS) as client:
        response = client.post("/expenses", json=payload, headers=headers)
    response.raise_for_status()
    return response.json()


def list_expenses() -> list[dict[str, object]]:
    """GET all expenses (a read endpoint, no auth needed)."""
    with httpx.Client(base_url=API_BASE, timeout=TIMEOUT_SECONDS) as client:
        response = client.get("/expenses")
    response.raise_for_status()
    return response.json()


def fetch_insights() -> dict[str, object]:
    """GET the LLM spending-insights object (``{"insight": {...}}``)."""
    with httpx.Client(base_url=API_BASE, timeout=TIMEOUT_SECONDS) as client:
        response = client.get("/reports/insights")
    response.raise_for_status()
    return response.json()


def expenses_as_rows(expenses: list[dict[str, object]]) -> list[dict[str, object]]:
    """Reshape raw API records into friendly, display-ready table rows."""
    rows: list[dict[str, object]] = []
    for expense in expenses:
        rows.append(
            {
                "ID": expense.get("id"),
                "Amount": format_amount(
                    expense.get("amount_minor"), expense.get("currency")
                ),
                "Base (INR)": format_rupees(expense.get("amount_base_minor")),
                "Category": expense.get("category"),
                "Submitted by": expense.get("submitted_by"),
                "Status": format_status(expense.get("status")),
                "Conversion": expense.get("conversion_status"),
                "Description": expense.get("description"),
                "Created": expense.get("created_at"),
            }
        )
    return rows


st.set_page_config(page_title="ExpenseFlow", page_icon="💸", layout="wide")
st.title("💸 ExpenseFlow")
st.caption("Submit expenses, track approvals, and get AI-generated spending insights.")

with st.sidebar:
    st.header("Settings")
    st.text_input("API base URL", value=API_BASE, disabled=True, help="Set via API_BASE.")
    st.caption(f"Connected to `{API_BASE}`")
    # The write key comes from the environment / .env (API_KEY) — not the UI.
    if API_KEY:
        st.caption("🔑 API key loaded from environment.")
    else:
        st.caption("⚠️ No API key found — set `API_KEY` in `.env` to submit expenses.")

# --- Submit a new expense ---------------------------------------------------
# ``submitting`` gates the button: it is flipped on before the POST and off
# after, with a rerun on each edge, so the button renders disabled for the whole
# in-flight run. ``submit_result`` carries the outcome across that final rerun.
st.session_state.setdefault("submitting", False)

st.subheader("Submit an expense")
with st.form("new_expense", clear_on_submit=False):
    col_amount, col_currency, col_category = st.columns([2, 1, 2])
    amount = col_amount.number_input(
        "Amount (major units, e.g. 45.00)",
        min_value=0.01,
        step=0.01,
        value=45.00,
        format="%.2f",
    )
    currency = col_currency.text_input("Currency", value="INR", max_chars=3)
    category = col_category.text_input("Category", value="Meals")
    description = st.text_area("Description", value="Team lunch")
    submitted_by = st.text_input(
        "Submitted by", value="", help="Required by the API to attribute the expense."
    )
    submit = st.form_submit_button(
        "Submitting…" if st.session_state.submitting else "Submit expense",
        disabled=st.session_state.submitting,
    )

# Phase 1 — a fresh click: validate, then flip the flag and rerun so the button
# comes back disabled before the network call runs.
if submit and not st.session_state.submitting:
    missing = [
        name
        for name, value in (
            ("currency", currency.strip()),
            ("category", category.strip()),
            ("description", description.strip()),
            ("submitted by", submitted_by.strip()),
        )
        if not value
    ]
    if missing:
        st.warning(f"Please fill in: {', '.join(missing)}.")
    elif not API_KEY:
        st.warning("No API key configured. Set `API_KEY` in `.env` and restart the app.")
    else:
        st.session_state.pending_payload = {
            "description": description.strip(),
            "amount_minor": to_minor_units(amount),
            "currency": currency.strip().upper(),
            "category": category.strip(),
            "submitted_by": submitted_by.strip(),
        }
        st.session_state.submitting = True
        st.rerun()

# Phase 2 — in flight: the button is disabled this run; make the call, stash the
# outcome, clear the flag, and rerun to re-enable the button.
if st.session_state.submitting:
    with st.spinner("Submitting expense…"):
        try:
            created = post_expense(st.session_state.pending_payload, API_KEY)
        except (httpx.HTTPStatusError, httpx.RequestError) as exc:
            st.session_state.submit_result = {"level": "error", "exc": exc}
        else:
            st.session_state.submit_result = {"level": "success", "created": created}
    st.session_state.submitting = False
    st.rerun()

# Show the outcome of the most recent submission (survives the re-enable rerun).
result = st.session_state.pop("submit_result", None)
if result and result["level"] == "success":
    created = result["created"]
    st.success(
        f"Created expense #{created.get('id')} "
        f"({format_rupees(created.get('amount_base_minor'))})."
    )
    if created.get("conversion_status") == "fx_unavailable":
        st.info(
            "The FX rate service was unavailable, so no base amount was recorded. "
            "The expense will be reconverted later."
        )
elif result and result["level"] == "error":
    report_error(result["exc"])

# --- List existing expenses -------------------------------------------------
st.subheader("Existing expenses")
if st.button("Refresh list"):
    pass  # Any interaction reruns the script; the fetch below runs every time.
try:
    expenses = list_expenses()
except (httpx.HTTPStatusError, httpx.RequestError) as exc:
    report_error(exc)
else:
    if expenses:
        st.dataframe(
            expenses_as_rows(expenses), width="stretch", hide_index=True
        )
    else:
        st.info("No expenses yet. Submit one above to get started.")

# --- Spending insights ------------------------------------------------------
st.subheader("Spending insights")
if st.button("Generate insights"):
    with st.spinner("Asking Claude to summarise your spending…"):
        try:
            data = fetch_insights()
        except (httpx.HTTPStatusError, httpx.RequestError) as exc:
            report_error(exc)
        else:
            insight = data.get("insight", {})
            summary = insight.get("summary") if isinstance(insight, dict) else None
            bullets = insight.get("bullets", []) if isinstance(insight, dict) else []
            st.markdown(f"**{summary or 'No summary available.'}**")
            if bullets:
                for bullet in bullets:
                    st.markdown(f"- {bullet}")
            else:
                st.info("No bullet insights were returned.")
