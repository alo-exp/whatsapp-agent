"""Pinned private journal used by both CSV delivery lanes."""
from contextlib import contextmanager
from pathlib import Path
import json
import os
import stat


def _identity(info):
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError("An owner-only 0700 journal is required.")
    return info.st_dev, info.st_ino


class Journal:
    def __init__(self, path, fd):
        self.path = path
        self.fd = fd
        self.identity = _identity(os.fstat(fd))

    def is_current(self):
        try:
            return _identity(self.path.lstat()) == self.identity
        except (OSError, ValueError):
            return False

    def read(self, name, maximum):
        """Read one pinned record (mirrors wand_group_text._read_at checks).

        Fail-closed like _read_at: regular file, owner uid, nlink 1, no
        group/other permission bits, at most ``maximum`` bytes, journal
        still current. Raises FileNotFoundError when absent, ValueError
        when present but untrusted or oversize.
        """
        if not self.is_current() or not name or Path(name).name != name or name in {".", ".."}:
            raise ValueError("The pinned journal or record name changed.")
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                    or info.st_mode & 0o077):
                raise ValueError("Untrusted journal record.")
            data = stream.read(maximum + 1)
        if len(data) > maximum or not self.is_current():
            raise ValueError("Untrusted journal record.")
        return data

    def unlink(self, name):
        """Remove one record by name inside the pinned journal (dir_fd)."""
        if not self.is_current() or not name or Path(name).name != name or name in {".", ".."}:
            raise ValueError("The pinned journal or record name changed.")
        os.unlink(name, dir_fd=self.fd)

    def create(self, name, record):
        if not self.is_current() or not name or Path(name).name != name or name in {".", ".."}:
            raise ValueError("The pinned journal or record name changed.")
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=self.fd)
        with os.fdopen(fd, "w") as stream:
            stream.write(json.dumps(record, sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.fsync(self.fd)


@contextmanager
def open_journal(path):
    path = Path(path)
    if not path.is_absolute():
        raise ValueError("The journal path must be absolute.")
    original = _identity(path.lstat())
    canonical = path.resolve(strict=True)
    fd = os.open(canonical, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        journal = Journal(canonical, fd)
        if not journal.is_current() or journal.identity != original:
            raise ValueError("The journal changed while being acquired.")
        yield journal
    finally:
        os.close(fd)
