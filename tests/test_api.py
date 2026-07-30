"""API tests for ExpenseFlow, exercised through FastAPI's ``TestClient``.

Each test runs against a fresh, throwaway in-memory SQLite database: a
``StaticPool`` keeps a single shared connection alive for the engine's lifetime
(so the schema created on one checkout is visible to the next), and ``get_db`` is
overridden to hand out sessions bound to that engine. The real ``expenseflow.db``
file is never touched. The ``API_KEY`` environment variable is set to a known
test value so write endpoints can be authenticated.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app import fx
from app.db import Base, get_db
from app.main import app

TEST_API_KEY = "test-secret-key"
AUTH_HEADERS = {"X-API-Key": TEST_API_KEY}

# A minimal valid create payload; individual tests override fields as needed.
# INR is the base currency, so creating one needs no live FX call.
_VALID_EXPENSE: dict[str, object] = {
    "description": "Team lunch",
    "amount_minor": 4500,
    "currency": "INR",
    "category": "Meals",
    "submitted_by": "Rishi",
}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Yield a ``TestClient`` backed by a fresh in-memory DB, isolated per test.

    Creates a new engine + schema, points ``get_db`` at it via a dependency
    override, and sets a known ``API_KEY`` for write-endpoint auth. Everything is
    torn down afterwards so no state leaks between tests. The client is not
    entered as a context manager, so the app lifespan (which would call
    ``init_db`` against the real SQLite file) never runs.
    """
    monkeypatch.setenv("API_KEY", TEST_API_KEY)
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    TestingSession = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
    )

    def override_get_db() -> Iterator[Session]:
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def _create(client: TestClient, **overrides: object) -> dict[str, object]:
    """POST a valid, authenticated expense (with overrides) and return the body."""
    payload = {**_VALID_EXPENSE, **overrides}
    response = client.post("/expenses", json=payload, headers=AUTH_HEADERS)
    assert response.status_code == 201, response.text
    return response.json()


def test_create_expense_returns_pending_with_id(client: TestClient) -> None:
    """A newly created expense comes back with an integer id and pending status."""
    body = _create(client)

    assert isinstance(body["id"], int)
    assert body["status"] == "pending"
    assert body["description"] == "Team lunch"
    assert body["amount_minor"] == 4500


def test_list_filters_by_status(client: TestClient) -> None:
    """``GET /expenses?status=...`` returns only expenses in that approval state."""
    pending = _create(client, description="Still pending")
    approved = _create(client, description="To be approved")
    client.post(f"/expenses/{approved['id']}/approve", headers=AUTH_HEADERS)

    pending_ids = {e["id"] for e in client.get("/expenses?status=pending").json()}
    approved_ids = {e["id"] for e in client.get("/expenses?status=approved").json()}

    assert pending["id"] in pending_ids
    assert approved["id"] not in pending_ids
    assert approved_ids == {approved["id"]}


def test_get_missing_id_returns_404(client: TestClient) -> None:
    """Fetching an id that does not exist yields ``404 Not Found``."""
    response = client.get("/expenses/999999")

    assert response.status_code == 404


def test_approve_flips_status(client: TestClient) -> None:
    """Approving a pending expense transitions its status to approved."""
    created = _create(client)

    response = client.post(f"/expenses/{created['id']}/approve", headers=AUTH_HEADERS)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "approved"


def test_approving_already_approved_is_conflict(client: TestClient) -> None:
    """A second decision on a decided expense is rejected with ``409 Conflict``.

    ``assert_pending`` in ``app/routes.py`` guards the approval state machine so a
    prior decision cannot be silently overwritten (documented in CLAUDE.md).
    """
    created = _create(client)
    approve_url = f"/expenses/{created['id']}/approve"
    assert client.post(approve_url, headers=AUTH_HEADERS).status_code == 200

    second = client.post(approve_url, headers=AUTH_HEADERS)

    assert second.status_code == 409


def test_write_without_api_key_is_401(client: TestClient) -> None:
    """A write request missing the ``X-API-Key`` header is rejected with ``401``."""
    response = client.post("/expenses", json=_VALID_EXPENSE)  # no auth header

    assert response.status_code == 401


def test_fx_unavailable_when_rate_api_unreachable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An FX outage stores the expense with ``conversion_status=fx_unavailable``.

    The rate lookup is monkeypatched to raise :class:`fx.FxUnavailable`, standing
    in for an unreachable rate API. The expense is still created (201), but with
    no base amount and flagged for a later retry.
    """

    def _unreachable(currency: str) -> object:
        raise fx.FxUnavailable("simulated outage")

    monkeypatch.setattr(fx, "get_rate", _unreachable)

    body = _create(client, currency="USD", amount_minor=1000)

    assert body["conversion_status"] == "fx_unavailable"
    assert body["amount_base_minor"] is None
