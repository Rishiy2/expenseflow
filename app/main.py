"""FastAPI application entry point for ExpenseFlow.

Loads environment variables, creates the app, includes the expenses router and
creates the database tables on startup.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI

from app.db import init_db
from app.routes import reports_router, router

load_dotenv()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Create all database tables on startup."""
    init_db()
    yield


app = FastAPI(title="ExpenseFlow API", version="0.1.0", lifespan=lifespan)
app.include_router(router)
app.include_router(reports_router)
