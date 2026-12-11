"""Offline SQLite backup with cooperative ownership and atomic no-clobber publish."""

import os
import sqlite3
import stat
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

from signum.storage.owner import DatabaseOwner

REVISION = "0012_reachability_pressure"
COPY_TIMEOUT_SECONDS = 30.0


class BackupError(RuntimeError):
    """Backup failed or publication durability could not be confirmed."""


def _copy(source: Path, staging: Path) -> None:
    deadline = time.monotonic() + COPY_TIMEOUT_SECONDS

    def progress(status: int, remaining: int, total: int) -> None:
        if time.monotonic() > deadline:
            raise BackupError("backup unavailable")

    with (
        closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=1.0)) as src,
        closing(sqlite3.connect(staging, timeout=1.0)) as dst,
    ):
        src.execute("PRAGMA query_only=ON")
        if src.execute("SELECT version_num FROM alembic_version").fetchall() != [(REVISION,)]:
            raise BackupError("backup unavailable")
        src.backup(dst, pages=128, progress=progress, sleep=0.1)
        if dst.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
            raise BackupError("backup unavailable")
        if dst.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise BackupError("backup unavailable")
        if dst.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise BackupError("backup unavailable")
        if dst.execute("SELECT version_num FROM alembic_version").fetchall() != [(REVISION,)]:
            raise BackupError("backup unavailable")


def backup_database(source: Path, destination: Path) -> None:
    """Linux/POSIX offline backup; destination directory must be private and trusted."""
    if sys.platform == "win32":
        raise BackupError("backup unavailable")
    try:
        source = source.resolve(strict=True)
        parent = destination.parent.resolve(strict=True)
        info = parent.stat()
        if (
            not source.is_file()
            or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700
        ):
            raise BackupError("backup unavailable")
        target = parent / destination.name
        if any(
            os.path.lexists(str(target) + suffix)
            for suffix in ("", "-wal", "-shm", "-journal", ".owner.lock")
        ):
            raise BackupError("backup unavailable")
        owner = DatabaseOwner.acquire(source)
        try:
            fd, name = tempfile.mkstemp(prefix=".signum-backup-", dir=parent)
            os.close(fd)
            staging = Path(name)
            try:
                _copy(source, staging)
                if any(
                    os.path.lexists(str(staging) + suffix)
                    for suffix in ("-wal", "-shm", "-journal")
                ):
                    raise BackupError("backup unavailable")
                with staging.open("rb") as file:
                    os.fsync(file.fileno())
                # Hard-link publication is atomic and refuses an existing destination.
                os.link(staging, target)
            finally:
                staging.unlink(missing_ok=True)
            dir_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        finally:
            owner.close()
    except (OSError, sqlite3.Error, RuntimeError, ValueError):
        # If directory fsync failed after publication, a complete target can exist;
        # never claim success or delete a target which may already be visible.
        raise BackupError("backup unavailable") from None
