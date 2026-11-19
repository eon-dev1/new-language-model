"""
Tests for db_backup.py — verify credentials don't leak to process listing,
and that a failed mongodump doesn't echo its stderr back to the client.
"""

import contextlib
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException


def _mode_and_text(path: Path) -> tuple[int, str]:
    """Permission bits and content of a file (sync, so async fakes can call it)."""
    return path.stat().st_mode & 0o777, path.read_text()


class TestBackupCredentialHandling:
    """Verify mongodump receives credentials via config file, not CLI args."""

    @pytest.mark.asyncio
    async def test_mongodump_cmd_has_no_uri_and_uses_config(self):
        """--uri= must not appear in args; --config= must appear instead."""
        captured_cmd = []

        async def fake_subprocess(*cmd, **kwargs):
            captured_cmd.extend(cmd)
            proc = MagicMock()
            proc.communicate = AsyncMock(return_value=(b"", b""))
            proc.returncode = 0
            proc.kill = MagicMock()
            proc.wait = AsyncMock()
            return proc

        mock_settings = MagicMock()
        mock_settings.mongodb_connection_string = "mongodb://user:secret@host/db"
        mock_settings.database_name = "nlm_db"

        with (
            patch("routes.db_backup.asyncio.create_subprocess_exec", side_effect=fake_subprocess),
            patch("routes.db_backup._find_mongodump", return_value="/fake/mongodump"),
            patch("routes.db_backup.resolve_writable_dir", return_value="/tmp/test_backup"),
        ):
            from routes.db_backup import BackupRequest, backup_database

            request = BackupRequest(output_dir="/tmp/test_backup")
            await backup_database(request, settings=mock_settings)

            # Key assertions: no --uri= leaked, --config= used instead
            for arg in captured_cmd:
                assert not str(arg).startswith("--uri="), f"Credentials leaked in CLI arg: {arg}"

            config_args = [a for a in captured_cmd if str(a).startswith("--config=")]
            assert len(config_args) == 1, f"Expected --config= flag, got args: {captured_cmd}"

    @pytest.mark.asyncio
    async def test_mongodump_failure_does_not_leak_stderr(self):
        """A failed mongodump must not echo its stderr (db name, temp config path) to the client."""
        stderr_sentinel = (
            b"SENTINEL_STDERR: connecting to mongodb://user:secret@host/nlm_translator"
        )

        async def fake_subprocess(*cmd, **kwargs):
            proc = MagicMock()
            proc.communicate = AsyncMock(return_value=(b"", stderr_sentinel))
            proc.returncode = 1
            proc.kill = MagicMock()
            proc.wait = AsyncMock()
            return proc

        mock_settings = MagicMock()
        mock_settings.mongodb_connection_string = "mongodb://user:secret@host/db"
        mock_settings.database_name = "nlm_db"

        with (
            patch("routes.db_backup.asyncio.create_subprocess_exec", side_effect=fake_subprocess),
            patch("routes.db_backup._find_mongodump", return_value="/fake/mongodump"),
            patch("routes.db_backup.resolve_writable_dir", return_value="/tmp/test_backup"),
            patch("routes.db_backup.shutil.rmtree"),
        ):
            from routes.db_backup import BackupRequest, backup_database

            request = BackupRequest(output_dir="/tmp/test_backup")
            with pytest.raises(HTTPException) as exc_info:
                await backup_database(request, settings=mock_settings)

            assert "SENTINEL_STDERR" not in exc_info.value.detail
            assert exc_info.value.detail == "Backup failed"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("returncode", [0, 1])
    async def test_credentials_file_is_private_while_used_and_deleted_after(self, returncode):
        """The temp --config file holds the URI: owner-read-only while mongodump runs, removed after."""
        seen = {}

        async def fake_subprocess(*cmd, **kwargs):
            config_arg = next(a for a in cmd if str(a).startswith("--config="))
            config_path = Path(config_arg.removeprefix("--config="))
            seen["path"] = config_path
            seen["mode"], seen["content"] = _mode_and_text(config_path)
            proc = MagicMock()
            proc.communicate = AsyncMock(return_value=(b"", b""))
            proc.returncode = returncode
            proc.kill = MagicMock()
            proc.wait = AsyncMock()
            return proc

        # No userinfo needed: the test only checks that this exact URI is what lands in the file.
        uri = "mongodb://example.invalid/nlm_db"
        mock_settings = MagicMock()
        mock_settings.mongodb_connection_string = uri
        mock_settings.database_name = "nlm_db"

        with (
            patch("routes.db_backup.asyncio.create_subprocess_exec", side_effect=fake_subprocess),
            patch("routes.db_backup._find_mongodump", return_value="/fake/mongodump"),
            patch("routes.db_backup.resolve_writable_dir", return_value="/tmp/test_backup"),
            patch("routes.db_backup.shutil.rmtree"),
        ):
            from routes.db_backup import BackupRequest, backup_database

            request = BackupRequest(output_dir="/tmp/test_backup")
            # returncode 1 raises "Backup failed"; cleanup must still have happened.
            with contextlib.suppress(HTTPException):
                await backup_database(request, settings=mock_settings)

        assert uri in seen["content"]
        if sys.platform != "win32":
            assert seen["mode"] == 0o400
        assert not seen["path"].exists()

    @pytest.mark.skipif(sys.platform == "win32", reason="the chmod step is skipped on Windows")
    @pytest.mark.asyncio
    async def test_credentials_file_deleted_when_chmod_fails(self):
        """Anything failing after the temp config file is written must still delete it."""
        created = []

        def failing_chmod(path, mode, **kwargs):
            created.append(path)
            raise OSError("chmod failed")

        mock_settings = MagicMock()
        mock_settings.mongodb_connection_string = "mongodb://example.invalid/nlm_db"
        mock_settings.database_name = "nlm_db"

        with (
            patch.object(Path, "chmod", autospec=True, side_effect=failing_chmod),
            patch("routes.db_backup.asyncio.create_subprocess_exec") as spawn,
            patch("routes.db_backup._find_mongodump", return_value="/fake/mongodump"),
            patch("routes.db_backup.resolve_writable_dir", return_value="/tmp/test_backup"),
        ):
            from routes.db_backup import BackupRequest, backup_database

            request = BackupRequest(output_dir="/tmp/test_backup")
            try:
                with pytest.raises(HTTPException):
                    await backup_database(request, settings=mock_settings)

                assert len(created) == 1
                assert not created[0].exists()
                spawn.assert_not_called()
            finally:
                for leaked in created:
                    leaked.unlink(missing_ok=True)  # don't leave it behind if the assert failed
