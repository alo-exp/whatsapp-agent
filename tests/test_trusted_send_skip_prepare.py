"""val3 F2 (triage option a) as amended by the owner (val4 F2 Option 2):
resolver-backed prepare guard in BOTH modes.

A temp wacli-schema WAL store holds one DM contact whose only name is
its self-chosen push_name ("Bob"). With skip_draft on AND off,
prepare_message must refuse it as recipient_unverified_name, carry the
candidate {name, type, jid, matched_on}, and write no draft (the real
wand_trusted_resolve guard, reached through the default resolver).
This proves the fix end-to-end instead of only through FakeResolver
flags.

Never touches the real store/config/socket: the store and journal are
temp dirs and prepare never connects to the fake daemon socket.
"""
import os
import sqlite3
import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(TESTS_DIR))

import wand_trusted_send
from e2e_support import DDL
from test_trusted_send import NOW0, TrustedCase

PUSH_JID = "15550109999@s.whatsapp.net"


class SkipPrepareResolverBackedTests(TrustedCase):
    """TrustedCase supplies settings()/journal_files() and a fake
    daemon socket that prepare_message never dials; resolve=None
    exercises the real default resolver against the temp store."""

    def setUp(self):
        super().setUp()
        self.db = self.store / "wacli.db"
        self.writer = sqlite3.connect(str(self.db))
        self.addCleanup(self._close_writer)
        self.writer.execute("PRAGMA journal_mode=WAL")
        self.writer.execute("PRAGMA wal_autocheckpoint=0")
        self.writer.executescript(DDL)
        self.writer.execute(
            "INSERT INTO contacts(jid,phone,push_name,full_name,first_name,"
            "business_name,system_name,updated_at) "
            "VALUES(?,?,?,?,?,?,?,1)",
            (PUSH_JID, None, "Bob", None, None, None, None))
        self.writer.commit()
        self._chmod_all()

    def _close_writer(self):
        try:
            self.writer.close()
        except Exception:
            pass

    def _chmod_all(self):
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(self.db) + suffix)
            if p.exists():
                os.chmod(str(p), 0o600)

    def _prepare_real(self, recipient, skip):
        return wand_trusted_send.call(
            "prepare_message", {"recipient": recipient, "text": "hello Bob"},
            self.settings(skip=skip), now=NOW0)

    def test_skip_on_push_name_only_refused_no_draft(self):
        payload, is_err = self._prepare_real("Bob", skip=True)
        self.assertTrue(is_err, payload)
        self.assertEqual(payload["code"], "recipient_unverified_name", payload)
        self.assertEqual(set(payload),
                         {"status", "code", "reason", "candidates"}, payload)
        self.assertEqual(payload["candidates"],
                         [{"name": "Bob", "type": "dm", "jid": PUSH_JID,
                           "matched_on": "push_name"}], payload)
        self.assertEqual(self.journal_files(), [])
        self.assertEqual(self.daemon.connections, 0)

    def test_skip_off_push_name_only_prepares_for_review(self):
        # Owner decision (val4 F2 Option 2) supersedes the old val3 F2
        # skip-off behaviour: the same refusal, with candidate, in
        # skip-off mode too. (Test name kept for traceability.)
        payload, is_err = self._prepare_real("Bob", skip=False)
        self.assertTrue(is_err, payload)
        self.assertEqual(payload["code"], "recipient_unverified_name", payload)
        self.assertEqual(payload["candidates"],
                         [{"name": "Bob", "type": "dm", "jid": PUSH_JID,
                           "matched_on": "push_name"}], payload)
        self.assertEqual(self.journal_files(), [])
        self.assertEqual(self.daemon.connections, 0)


if __name__ == "__main__":
    unittest.main()
