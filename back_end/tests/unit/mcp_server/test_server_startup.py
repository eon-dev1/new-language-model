"""
Startup tests for ``python -m mcp_server.server``: the process creates the
SQLite database before it starts serving, and a failure there is fatal and
happens before the "waiting for client connection" banner.

Each test runs the server as a subprocess with stdin at EOF, which makes
``mcp.run`` return right away, and with the home directory redirected to
``tmp_path`` so the real ``~/.nlm/data/`` is never touched. ``Path.home()``
reads ``HOME`` on POSIX and ``USERPROFILE`` on Windows, so both are set. The
rest of the environment is kept: Python does not start on Windows without
``SYSTEMROOT``.

``timeout`` turns a hang (``mcp.run`` not returning on EOF) into a failure
instead of a blocked suite.
"""

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from db_connector.sqlite_schema import REQUIRED_LANGUAGES

BACK_END_DIR = Path(__file__).resolve().parents[3]
BANNER_TEXT = "waiting for client connection"


def _run_server(home: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "mcp_server.server"],
        check=False,  # the tests assert on the exit code themselves
        cwd=BACK_END_DIR,
        env={**os.environ, "HOME": str(home), "USERPROFILE": str(home)},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_startup_creates_database(tmp_path):
    result = _run_server(tmp_path)

    assert result.returncode == 0, result.stderr
    # stdout is the JSON-RPC channel; nothing else may be written to it.
    assert result.stdout == ""
    # Positive control for the failure test's negative assertion: if the banner
    # is reworded, this fails and forces that assertion to be updated too.
    assert BANNER_TEXT in result.stderr

    db_path = tmp_path / ".nlm" / "data" / "nlm.sqlite3"
    assert db_path.is_file()
    conn = sqlite3.connect(db_path)
    try:
        codes = {row[0] for row in conn.execute("SELECT language_code FROM languages")}
    finally:
        conn.close()
    assert codes == {language["language_code"] for language in REQUIRED_LANGUAGES}


def test_startup_failure_is_fatal_before_the_banner(tmp_path):
    # A directory where the database file should be: SQLite cannot open it.
    (tmp_path / ".nlm" / "data" / "nlm.sqlite3").mkdir(parents=True)

    result = _run_server(tmp_path)

    assert result.returncode != 0
    # The exception type, not SQLite's message text, which may differ by platform.
    assert "sqlite3.OperationalError" in result.stderr
    assert BANNER_TEXT not in result.stderr
