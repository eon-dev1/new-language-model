# tests/unit/routes/conftest.py
"""
Pytest fixtures for FastAPI route testing.

Uses httpx AsyncClient with the actual FastAPI app for integration testing.
Two families of fixtures, one per database. A test uses one family, not both:
``sqlite_db`` makes Mongo unreachable, so it cannot be combined with
``connected_db`` / ``async_client``.

MongoDB (tests use the real MongoDB connection):

    mongodb_settings (sync)
           ↓
    connected_db (async, connected with auto-cleanup)
           ↓
    async_client (async, httpx client with app + db override)

SQLite (a fresh temp file per test; ``sqlite_db`` lives in tests/conftest.py):

    sqlite_db (async, temp file with schema, run_db default redirected)
           ↓
    sqlite_client (async, httpx client with app; no dependency override needed
                   because routes reach the file through run_db's default path)
"""

from collections.abc import AsyncGenerator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from db_connector.connection import MongoDBConnector
from db_connector.settings import MongoDBSettings
from main import app
from routes.dependencies import get_db

# === SETTINGS FIXTURES ===


@pytest.fixture(scope="module")
def mongodb_settings():
    """Load MongoDB settings from ~/.nlm/mongodb_credentials.env."""
    return MongoDBSettings.create_from_credentials()


# === DATABASE FIXTURES ===


@pytest_asyncio.fixture
async def connected_db(mongodb_settings) -> AsyncGenerator[MongoDBConnector]:
    """
    Provide a connected MongoDBConnector with automatic cleanup.

    Uses yield to ensure disconnect() is called even if test fails.
    """
    connector = MongoDBConnector(mongodb_settings)
    await connector.connect()
    yield connector
    await connector.disconnect()


# === CLIENT FIXTURES ===


@pytest_asyncio.fixture
async def async_client(connected_db) -> AsyncGenerator[AsyncClient]:
    """
    Provide an async HTTP client for testing FastAPI routes.

    Overrides the get_db dependency to use our test-scoped connection,
    ensuring consistent database state across test operations.
    """

    async def override_get_db():
        """Override dependency to use test-scoped connection."""
        yield connected_db

    # Override the dependency
    app.dependency_overrides[get_db] = override_get_db

    # Create async client with ASGI transport
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://localhost") as client:
        yield client

    # Clear overrides after test
    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def sqlite_client(sqlite_db) -> AsyncGenerator[AsyncClient]:
    """
    Provide an async HTTP client for testing routes backed by SQLite.

    Requests ``sqlite_db``, so every path-less ``run_db`` call a route makes
    reaches that test's temp file. Installs no ``get_db`` override and does not
    touch ``app.dependency_overrides``.
    """
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://localhost") as client:
        yield client


# === CLEANUP FIXTURES ===


@pytest_asyncio.fixture
async def clean_test_language(connected_db) -> AsyncGenerator[str]:
    """
    Provide a unique test language code and clean up after test.

    Removes any documents created during the test from all collections.
    """
    import uuid

    test_language = f"test_lang_{uuid.uuid4().hex[:8]}"

    yield test_language

    # Cleanup: Remove test data from all collections
    database = connected_db.get_database()
    collections = ["dictionaries", "grammar_systems", "bible_texts", "bible_books", "languages"]

    for collection_name in collections:
        collection = database[collection_name]
        await collection.delete_many({"language_code": test_language})
