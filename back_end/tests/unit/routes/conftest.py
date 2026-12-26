# tests/unit/routes/conftest.py
"""
Pytest fixtures for FastAPI route testing.

Uses httpx AsyncClient with the actual FastAPI app for integration testing. The
database is a fresh temp SQLite file per test (``sqlite_db`` lives in
tests/conftest.py):

    sqlite_db (async, temp file with schema, run_db default redirected)
           ↓
    sqlite_client (async, httpx client with app; routes reach the file through
                   run_db's default path)
"""

from collections.abc import AsyncGenerator

import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from main import app


@pytest_asyncio.fixture
async def sqlite_client(sqlite_db) -> AsyncGenerator[AsyncClient]:
    """
    Provide an async HTTP client for testing routes backed by SQLite.

    Requests ``sqlite_db``, so every path-less ``run_db`` call a route makes
    reaches that test's temp file.
    """
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://localhost") as client:
        yield client
