"""Database wiring for ExpenseFlow.

Provides the SQLAlchemy engine, a session factory, the declarative ``Base`` that
models inherit from, a FastAPI ``get_db`` dependency, and ``init_db`` which
creates all tables. SQLite (file ``expenseflow.db``) is used for the PoC.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

load_dotenv()

# Default to the PoC SQLite file in the project root; allow an override so tests
# can point at an in-memory or throwaway database. Not a secret, so a plain
# default is fine.
DATABASE_URL: str = os.getenv("DATABASE_URL", "sqlite:///./expenseflow.db")

# ``check_same_thread`` must be disabled for SQLite because FastAPI serves
# requests from a threadpool and a session may be touched by a different thread
# than the one that created it.
_connect_args: dict[str, object] = (
    {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
)

engine: Engine = create_engine(DATABASE_URL, connect_args=_connect_args, future=True)

SessionLocal: sessionmaker[Session] = sessionmaker(
    bind=engine, autoflush=False, autocommit=False, future=True
)


class Base(DeclarativeBase):
    """Declarative base class that all ORM models inherit from."""


def get_db() -> Iterator[Session]:
    """Yield a database session for the lifetime of a request, then close it.

    Used as a FastAPI dependency: ``db: Session = Depends(get_db)``.
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    """Create all tables declared on ``Base``.

    Imports the models module for its side effect of registering every model on
    ``Base.metadata`` before the tables are created.
    """
    from app import models  # noqa: F401  (import registers models on Base.metadata)

    Base.metadata.create_all(bind=engine)
