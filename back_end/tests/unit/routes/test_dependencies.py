# tests/unit/routes/test_dependencies.py
"""
Tests for routes/dependencies.py — api_error must not leak exception text, and
resolve_writable_dir must accept only existing, writable directories.
"""

import os
import sys

import pytest
from fastapi import HTTPException

from routes.dependencies import api_error, resolve_writable_dir


def test_api_error_does_not_leak_exception_text():
    exc = api_error("do the thing", RuntimeError("SENTINEL_SECRET"))
    assert "SENTINEL_SECRET" not in exc.detail
    assert exc.detail == "do the thing failed"


def test_resolve_writable_dir_returns_normalized_real_path(tmp_path):
    (tmp_path / "sub").mkdir()
    resolved = resolve_writable_dir(str(tmp_path / "sub" / ".."))
    assert resolved == str(tmp_path.resolve())


def test_resolve_writable_dir_rejects_missing_directory(tmp_path):
    with pytest.raises(HTTPException) as exc_info:
        resolve_writable_dir(str(tmp_path / "missing"))
    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "output_dir does not exist or is not a directory"


def test_resolve_writable_dir_rejects_a_file(tmp_path):
    a_file = tmp_path / "file.txt"
    a_file.write_text("x")
    with pytest.raises(HTTPException) as exc_info:
        resolve_writable_dir(str(a_file))
    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "output_dir does not exist or is not a directory"


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permission bits enforced (not Windows, not root)",
)
def test_resolve_writable_dir_rejects_unwritable_directory(tmp_path):
    read_only = tmp_path / "read_only"
    read_only.mkdir()
    read_only.chmod(0o500)
    try:
        with pytest.raises(HTTPException) as exc_info:
            resolve_writable_dir(str(read_only))
    finally:
        read_only.chmod(0o700)  # let pytest clean up tmp_path
    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "output_dir is not writable"
