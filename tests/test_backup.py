import sqlite3
import stat
import sys
from contextlib import closing
from pathlib import Path

import pytest

from signum.storage.backup import BackupError, backup_database
from signum.storage.engine import database_engine, migrate
from signum.storage.owner import DatabaseOwner
from signum.storage.store import AdmissionStore

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX backup publication")


@pytest.fixture
def database(tmp_path: Path) -> Path:
    tmp_path.chmod(0o700)
    path = tmp_path / "source.sqlite3"
    engine = database_engine(path)
    try:
        migrate(engine)
        AdmissionStore.activate(engine).provision("gw_" + "a" * 32)
    finally:
        engine.dispose()
    return path


def test_backup_verified_private_and_no_clobber(database: Path) -> None:
    target = database.with_name("backup.sqlite3")
    with closing(sqlite3.connect(database)) as conn:
        original = conn.execute("SELECT * FROM gateways").fetchall()
        epoch = conn.execute("SELECT * FROM admission_epoch").fetchall()
    backup_database(database, target)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    with closing(sqlite3.connect(target)) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone() == ("delete",)
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT * FROM gateways").fetchall() == original
        assert conn.execute("SELECT * FROM admission_epoch").fetchall() == epoch
    before = target.read_bytes()
    with pytest.raises(BackupError):
        backup_database(database, target)
    assert target.read_bytes() == before
    assert not list(target.parent.glob(".signum-backup-*"))


def test_backup_refuses_owner_and_unsafe_destination(database: Path) -> None:
    target = database.with_name("backup.sqlite3")
    owner = DatabaseOwner.acquire(database)
    try:
        with pytest.raises(BackupError):
            backup_database(database, target)
        assert not target.exists()
    finally:
        owner.close()
    victim = database.with_name("victim")
    victim.write_bytes(b"keep")
    target.symlink_to(victim)
    with pytest.raises(BackupError):
        backup_database(database, target)
    assert target.is_symlink() and victim.read_bytes() == b"keep"
    target.unlink()
    sidecar = target.with_name(target.name + "-wal")
    sidecar.write_bytes(b"keep")
    with pytest.raises(BackupError):
        backup_database(database, target)
    assert not target.exists() and sidecar.read_bytes() == b"keep"
    public = database.parent / "public"
    public.mkdir(mode=0o755)
    public.chmod(0o755)
    with pytest.raises(BackupError):
        backup_database(database, public / "backup.sqlite3")


def test_backup_refuses_invalid_or_missing_source(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    source = tmp_path / "source.sqlite3"
    target = tmp_path / "backup.sqlite3"
    with pytest.raises(BackupError):
        backup_database(source, target)
    assert not source.exists() and not target.exists()
    source.write_bytes(b"not a database")
    with pytest.raises(BackupError):
        backup_database(source, target)
    assert not target.exists() and source.read_bytes() == b"not a database"
    assert not list(tmp_path.glob(".signum-backup-*"))
