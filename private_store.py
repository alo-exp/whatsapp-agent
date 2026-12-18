"""Fail-closed private read-only access to the local wacli store.

Factored out of whatsapp_read._run_query (spec section 2) so the trusted
resolver can reuse the exact same opener. Every failure raises StoreError;
callers map it to their own reporting (for example whatsapp_read's _Fail
messages, or the resolver's store_unavailable code).
"""
import os
import sqlite3
import stat
import time
from pathlib import Path


class StoreError(Exception):
    """The private store is unavailable or fails its privacy checks."""


class ConfigStoreError(StoreError):
    """Privacy failure of wacli.db or a -wal/-shm sidecar (Finding 2).

    whatsapp_read maps this kind to origin/main's "Configuration
    unavailable." message (its former _check_private_file(dbpath) /
    sidecar checks), while every other StoreError there still maps to
    "Stored snapshot unavailable.". The trusted resolver treats both
    identically (store_unavailable), since it catches StoreError.
    """


def _uid_ok(info):
    try:
        return os.getuid() == info.st_uid
    except AttributeError:
        return True


def check_private_file(path):
    """Require an owner-only regular file (0600 or stricter, nlink 1, owner uid)."""
    try:
        info = os.lstat(path)
    except (OSError, TypeError, ValueError):
        raise StoreError("Private file unavailable.") from None
    if (not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
            or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) & 0o077
            or not _uid_ok(info)):
        raise StoreError("Private file unavailable.")


def check_private_dir(path):
    """Require an owner-only directory (0700 or stricter, owner uid)."""
    try:
        info = os.lstat(path)
    except (OSError, TypeError, ValueError):
        raise StoreError("Private directory unavailable.") from None
    if (not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077
            or not _uid_ok(info)):
        raise StoreError("Private directory unavailable.")


def open_store_readonly(store_path, deadline=None):
    """Open <store>/wacli.db read-only, failing closed on any privacy problem.

    ``store_path`` is the store directory (str or Path). ``deadline`` is an
    optional time.monotonic() deadline enforced through a sqlite progress
    handler; once it passes, running statements abort with
    sqlite3.OperationalError. When omitted, no progress handler is set.

    Returns a sqlite3.Connection with query_only on and busy_timeout 2000.
    Raises StoreError if the store dir or database is not private, if a
    WAL-mode database lacks private -wal/-shm sidecars, or if the database
    cannot be opened. Privacy failures of the database or its sidecars
    raise ConfigStoreError (a StoreError subclass) so whatsapp_read can
    restore origin/main's "Configuration unavailable." message for them.
    Never creates files in the store.
    """
    try:
        store = Path(store_path)
        dbpath = store / "wacli.db"
        check_private_dir(store)
        try:
            check_private_file(dbpath)
        except StoreError:
            raise ConfigStoreError("Private file unavailable.") from None
        try:
            with open(dbpath, "rb") as fh:
                header = fh.read(20)
        except (OSError, TypeError, ValueError):
            raise StoreError("Stored snapshot unavailable.") from None
        if len(header) >= 20 and (header[18] == 2 or header[19] == 2):
            # WAL-mode database: owner-only sidecars must already exist.
            for side in ("-wal", "-shm"):
                try:
                    check_private_file(str(dbpath) + side)
                except StoreError:
                    raise ConfigStoreError("Private file unavailable.") from None
        limit = deadline

        def _progress():
            if limit is not None and time.monotonic() > limit:
                return 1
            return 0

        try:
            uri = dbpath.resolve().as_uri() + "?mode=ro&readonly_shm=1"
            conn = sqlite3.connect(uri, uri=True, timeout=2.0, isolation_level=None)
        except (sqlite3.Error, OSError, ValueError, TypeError):
            raise StoreError("Stored snapshot unavailable.") from None
        try:
            if limit is not None:
                conn.set_progress_handler(_progress, 1000)
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA busy_timeout=2000")
        except (sqlite3.Error, OSError, ValueError, TypeError):
            try:
                conn.close()
            except Exception:
                pass
            raise StoreError("Stored snapshot unavailable.") from None
        return conn
    except StoreError:
        raise
    except (sqlite3.Error, OSError, ValueError, TypeError, RuntimeError):
        raise StoreError("Stored snapshot unavailable.") from None
