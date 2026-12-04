"""Cooperative runtime/CLI exclusion for a local SQLite database.

The persistent lock inode must never be unlinked while a process may own it.
The state directory is trusted and private; this is not protection against
an administrator directly opening SQLite or bypassing the supported CLI.
"""

import os
import stat
import sys
from pathlib import Path
from typing import Self

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl


class DatabaseOwner:
    def __init__(self, fd: int) -> None:
        self._fd: int | None = fd

    @classmethod
    def acquire(cls, path: Path) -> Self:
        canonical = path.resolve()
        lock = canonical.with_suffix(canonical.suffix + ".owner.lock")
        fd: int | None = None
        try:
            flags = os.O_CREAT | os.O_RDWR
            if sys.platform != "win32":
                flags |= os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
            fd = os.open(lock, flags, 0o600)
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise OSError("not a regular lock file")
            if sys.platform != "win32":
                if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
                    raise OSError("unsafe lock file")
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return cls(fd)
        except (OSError, ValueError):
            if fd is not None:
                os.close(fd)
            raise RuntimeError("database owner unavailable") from None

    def close(self) -> None:
        if self._fd is not None:
            fd = self._fd
            self._fd = None
            os.close(fd)
