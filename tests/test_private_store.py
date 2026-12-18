"""Unit tests for private_store (spec section 2, Executor A). No live store."""
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import private_store  # noqa: E402


class PrivateStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.store = self.root / "store"
        self.store.mkdir(mode=0o700)
        os.chmod(self.store, 0o700)
        os.chmod(self.root, 0o700)
        self.db = self.store / "wacli.db"
        self._make_db()

    def tearDown(self):
        self.tmp.cleanup()

    def _make_db(self, wal=False):
        if self.db.exists():
            self.db.unlink()
        conn = sqlite3.connect(str(self.db))
        try:
            if wal:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA wal_autocheckpoint=0")
            conn.execute("CREATE TABLE messages(rowid INTEGER PRIMARY KEY, text TEXT)")
            conn.execute("INSERT INTO messages(text) VALUES('hello')")
            conn.commit()
        finally:
            conn.close()
        os.chmod(self.db, 0o600)
        if wal:
            for suffix in ("-wal", "-shm"):
                side = Path(str(self.db) + suffix)
                if side.exists():
                    os.chmod(side, 0o600)

    def open_store(self, deadline=None):
        return private_store.open_store_readonly(self.store, deadline)

    # --- check_private_file / check_private_dir ---
    def test_check_private_file_accepts_owner_only_regular_file(self):
        private_store.check_private_file(self.db)
        private_store.check_private_file(str(self.db))

    def test_check_private_file_rejects_bad_modes_and_kinds(self):
        os.chmod(self.db, 0o644)
        with self.assertRaises(private_store.StoreError):
            private_store.check_private_file(self.db)
        os.chmod(self.db, 0o600)
        with self.assertRaises(private_store.StoreError):
            private_store.check_private_file(self.root / "missing.db")
        link = self.root / "link.db"
        link.symlink_to(self.db)
        with self.assertRaises(private_store.StoreError):
            private_store.check_private_file(link)
        hard = self.root / "hard.db"
        os.link(str(self.db), str(hard))
        with self.assertRaises(private_store.StoreError):
            private_store.check_private_file(hard)
        with self.assertRaises(private_store.StoreError):
            private_store.check_private_file(self.store)

    def test_check_private_dir_accepts_0700_and_rejects_others(self):
        private_store.check_private_dir(self.store)
        private_store.check_private_dir(str(self.store))
        os.chmod(self.store, 0o750)
        with self.assertRaises(private_store.StoreError):
            private_store.check_private_dir(self.store)
        os.chmod(self.store, 0o700)
        with self.assertRaises(private_store.StoreError):
            private_store.check_private_dir(self.root / "missing-dir")
        with self.assertRaises(private_store.StoreError):
            private_store.check_private_dir(self.db)
        link = self.root / "link-dir"
        link.symlink_to(self.store, target_is_directory=True)
        with self.assertRaises(private_store.StoreError):
            private_store.check_private_dir(link)

    # --- open_store_readonly happy path ---
    def test_open_readonly_queries_and_pragmas(self):
        conn = self.open_store()
        try:
            self.assertEqual(conn.execute("SELECT text FROM messages").fetchone()[0], "hello")
            self.assertEqual(conn.execute("PRAGMA query_only").fetchone()[0], 1)
            self.assertEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], 2000)
            with self.assertRaises(sqlite3.Error):
                conn.execute("INSERT INTO messages(text) VALUES('x')")
        finally:
            conn.close()

    def test_open_accepts_string_path(self):
        conn = private_store.open_store_readonly(str(self.store))
        try:
            self.assertEqual(conn.execute("SELECT count(*) FROM messages").fetchone()[0], 1)
        finally:
            conn.close()

    def test_open_failures_raise_store_error(self):
        with self.assertRaises(private_store.StoreError):
            private_store.open_store_readonly(self.root / "missing-store")
        empty = self.root / "empty-store"
        empty.mkdir(mode=0o700)
        os.chmod(empty, 0o700)
        with self.assertRaises(private_store.StoreError):
            private_store.open_store_readonly(empty)
        os.chmod(self.db, 0o644)
        with self.assertRaises(private_store.StoreError):
            self.open_store()
        os.chmod(self.db, 0o600)
        os.chmod(self.store, 0o750)
        with self.assertRaises(private_store.StoreError):
            self.open_store()
        os.chmod(self.store, 0o700)
        real = self.root / "real.db"
        os.rename(str(self.db), str(real))
        self.db.symlink_to(real)
        with self.assertRaises(private_store.StoreError):
            self.open_store()

    # --- WAL sidecars ---
    def _held_wal_writer(self):
        if self.db.exists():
            self.db.unlink()
        writer = sqlite3.connect(str(self.db))
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("CREATE TABLE t(x)")
        writer.execute("INSERT INTO t VALUES(42)")
        writer.commit()
        os.chmod(self.db, 0o600)
        for suffix in ("-wal", "-shm"):
            os.chmod(str(self.db) + suffix, 0o600)
        return writer

    def test_wal_uncheckpointed_visible_through_readonly_open(self):
        writer = self._held_wal_writer()
        try:
            wal = Path(str(self.db) + "-wal")
            self.assertGreater(wal.stat().st_size, 0)
            before = sorted(p.name for p in self.store.iterdir())
            conn = self.open_store()
            try:
                self.assertEqual(conn.execute("SELECT x FROM t").fetchone()[0], 42)
            finally:
                conn.close()
            self.assertEqual(before, sorted(p.name for p in self.store.iterdir()))
        finally:
            writer.close()

    def test_wal_nonprivate_sidecar_fails_closed(self):
        writer = self._held_wal_writer()
        wal = Path(str(self.db) + "-wal")
        try:
            os.chmod(wal, 0o644)
            with self.assertRaises(private_store.StoreError):
                self.open_store()
            os.chmod(wal, 0o600)
        finally:
            writer.close()

    def test_wal_missing_sidecars_fail_closed_and_create_nothing(self):
        self._make_db(wal=True)
        header = self.db.read_bytes()[:20]
        self.assertTrue(header[18] == 2 or header[19] == 2, header)
        for suffix in ("-wal", "-shm"):
            side = Path(str(self.db) + suffix)
            if side.exists():
                side.unlink()
        with self.assertRaises(private_store.StoreError):
            self.open_store()
        self.assertFalse(Path(str(self.db) + "-wal").exists())
        self.assertFalse(Path(str(self.db) + "-shm").exists())

    # --- deadline via progress handler ---
    def test_past_deadline_aborts_long_query_and_future_deadline_completes(self):
        conn = self.open_store(deadline=time.monotonic() - 1)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute(
                    "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c "
                    "LIMIT 1000000) SELECT count(*) FROM c").fetchone()
        finally:
            conn.close()
        conn = self.open_store(deadline=time.monotonic() + 60)
        try:
            self.assertEqual(
                conn.execute(
                    "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c "
                    "LIMIT 100000) SELECT count(*) FROM c").fetchone()[0], 100000)
        finally:
            conn.close()



    def _is_config_error(self, exc):
        # Behavioural distinction without assuming the green API shape:
        # pass iff the exception is a ConfigStoreError when that class
        # exists, else iff it is a distinct (sub)type from plain StoreError.
        cls = getattr(private_store, "ConfigStoreError", None)
        if cls is not None:
            return isinstance(exc, cls)
        return type(exc) is not private_store.StoreError

    # --- Finding 2: db/sidecar privacy failures are distinguishable ---
    def test_open_nonprivate_db_raises_config_store_error(self):
        # A 0644 wacli.db must raise a StoreError subclass distinguishable
        # from a plain snapshot failure, so whatsapp_read can restore
        # origin/main's "Configuration unavailable." message for it.
        os.chmod(self.db, 0o644)
        try:
            with self.assertRaises(private_store.StoreError) as cm:
                self.open_store()
        finally:
            os.chmod(self.db, 0o600)
        self.assertTrue(self._is_config_error(cm.exception), repr(cm.exception))

    def test_open_nonprivate_wal_sidecar_raises_config_store_error(self):
        writer = self._held_wal_writer()
        wal = Path(str(self.db) + "-wal")
        try:
            os.chmod(wal, 0o644)
            with self.assertRaises(private_store.StoreError) as cm:
                self.open_store()
            self.assertTrue(self._is_config_error(cm.exception), repr(cm.exception))
        finally:
            try:
                os.chmod(wal, 0o600)
            except Exception:
                pass
            writer.close()

    def test_open_missing_db_raises_config_store_error(self):
        # Origin/main: a missing wacli.db fails _check_private_file(dbpath)
        # -> "Configuration unavailable." (before any stat/open attempt).
        self.db.unlink()
        with self.assertRaises(private_store.StoreError) as cm:
            self.open_store()
        self.assertTrue(self._is_config_error(cm.exception), repr(cm.exception))
        self.assertFalse(self.db.exists())

    def test_open_nonprivate_store_dir_is_not_config_store_error(self):
        # Store-dir failures mapped to "Stored snapshot unavailable." on
        # origin/main and must stay plain StoreError (not the config kind).
        os.chmod(self.store, 0o750)
        try:
            with self.assertRaises(private_store.StoreError) as cm:
                self.open_store()
            self.assertFalse(self._is_config_error(cm.exception), repr(cm.exception))
        finally:
            os.chmod(self.store, 0o700)


if __name__ == "__main__":
    unittest.main()
