# tests/unit/db_connector/conftest.py
"""Opt these tests out of the root guard on the default database path."""

import pytest


@pytest.fixture
def default_db_guard():
    """
    Opt out of the root ``default_db_guard``, which redirects ``_default_db_path``.

    The SQLite connection tests exist to check how the default path is resolved
    (through a patched ``Path.home``), so they must see the real function. With
    the guard active they would still pass, but only because its temp layout
    happens to match theirs, and a regression in the real function would go
    unnoticed.
    """
