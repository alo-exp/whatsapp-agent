"""Owner decision (val4 F2 Option 2): the section 5.6a unverified-name
rule applies in BOTH modes.

A recipient matched only on a stranger-chosen field (push_name,
business_name, or a DM's chat_name) is refused as
recipient_unverified_name with the candidate's {name, type, jid,
matched_on}, whether skip_draft is on or off: nothing is sent and no
draft/journal row is written. Re-instructing by JID, phone number or
saved (address-book) name then prepares normally with no further
prompt. Groups and address-book/phone/JID matches are unaffected.

Resolver-backed (resolve=None exercises the real wand_trusted_resolve
against a temp WAL store), except the by-draft send test which uses
TrustedCase's fake resolver and a hand-written draft record. Never
touches the real store/config/socket.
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

import wand_trusted_resolve as wr
import wand_trusted_send
from e2e_support import DDL
from test_trusted_send import NOW0, TrustedCase
from wand_trusted_resolve import RecipientError

PUSH_JID = "15550109999@s.whatsapp.net"   # push "Bob", saved full "Bob Full", phone below
PUSH_PHONE = "15550109999"
BIZ_JID = "15550108888@s.whatsapp.net"    # business_name only: "BizzyCo"
CHAT_JID = "15550107777@s.whatsapp.net"   # DM chats.name only: "Chatty DM" (no contact row)
SAVED_JID = "15550106666@s.whatsapp.net"  # full+push "Dana Full" (address-book match)
GRP_JID = "15550100001@g.us"              # group chats.name only: "Group Chat Only"

BOB_CANDIDATE = {"name": "Bob Full", "type": "dm", "jid": PUSH_JID,
                 "matched_on": "push_name"}


class UnverifiedBothModesTests(TrustedCase):
    def setUp(self):
        super().setUp()
        self.db = self.store / "wacli.db"
        self.writer = sqlite3.connect(str(self.db))
        self.addCleanup(self._close_writer)
        self.writer.execute("PRAGMA journal_mode=WAL")
        self.writer.execute("PRAGMA wal_autocheckpoint=0")
        self.writer.executescript(DDL)
        ins = ("INSERT INTO contacts(jid,phone,push_name,full_name,"
               "first_name,business_name,system_name,updated_at) "
               "VALUES(?,?,?,?,?,?,?,1)")
        self.writer.execute(ins, (PUSH_JID, PUSH_PHONE, "Bob", "Bob Full",
                                  None, None, None))
        self.writer.execute(ins, (BIZ_JID, "15550108888", None, None,
                                  None, "BizzyCo", None))
        self.writer.execute(ins, (SAVED_JID, None, "Dana Full", "Dana Full",
                                  None, None, None))
        self.writer.execute("INSERT INTO chats(jid,kind,name) VALUES(?,?,?)",
                            (CHAT_JID, "dm", "Chatty DM"))
        self.writer.execute(
            "INSERT INTO groups(jid,name,owner_jid,created_ts,is_parent,"
            "linked_parent_jid,left_at,updated_at) "
            "VALUES(?,?,?,?,0,NULL,NULL,1)", (GRP_JID, None, PUSH_JID, 1))
        self.writer.execute("INSERT INTO chats(jid,kind,name) VALUES(?,?,?)",
                            (GRP_JID, "group", "Group Chat Only"))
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
            "prepare_message", {"recipient": recipient, "text": "hello"},
            self.settings(skip=skip), now=NOW0)

    # --- refusal in both modes -------------------------------------------
    def test_skip_off_push_only_prepare_refused_no_draft(self):
        payload, is_err = self._prepare_real("Bob", skip=False)
        self.assertTrue(is_err, payload)
        self.assertEqual(payload["code"], "recipient_unverified_name", payload)
        self.assertEqual(self.journal_files(), [])
        self.assertEqual(self.daemon.connections, 0)

    def test_unverified_candidate_fields_both_modes(self):
        for skip in (False, True):
            with self.subTest(skip_draft=skip):
                payload, is_err = self._prepare_real("Bob", skip=skip)
                self.assertTrue(is_err, payload)
                self.assertEqual(payload["code"], "recipient_unverified_name",
                                 payload)
                self.assertEqual(set(payload),
                                 {"status", "code", "reason", "candidates"},
                                 payload)
                self.assertEqual(payload["candidates"], [BOB_CANDIDATE], payload)
                self.assertEqual(self.journal_files(), [])
                self.assertEqual(self.daemon.connections, 0)

    def test_business_only_refused_skip_off(self):
        payload, is_err = self._prepare_real("BizzyCo", skip=False)
        self.assertTrue(is_err, payload)
        self.assertEqual(payload["code"], "recipient_unverified_name", payload)
        self.assertEqual(payload["candidates"],
                         [{"name": "BizzyCo", "type": "dm", "jid": BIZ_JID,
                           "matched_on": "business_name"}], payload)
        self.assertEqual(self.journal_files(), [])

    def test_dm_chat_name_only_refused_skip_off(self):
        payload, is_err = self._prepare_real("Chatty DM", skip=False)
        self.assertTrue(is_err, payload)
        self.assertEqual(payload["code"], "recipient_unverified_name", payload)
        self.assertEqual(payload["candidates"],
                         [{"name": "Chatty DM", "type": "dm", "jid": CHAT_JID,
                           "matched_on": "chat_name"}], payload)
        self.assertEqual(self.journal_files(), [])

    def test_resolver_refuses_both_skip_flags(self):
        for skip in (False, True):
            with self.subTest(skip_draft=skip):
                with self.assertRaises(RecipientError) as cm:
                    wr.resolve(self.store, "Bob", skip_draft=skip)
                self.assertEqual(cm.exception.code,
                                 "recipient_unverified_name", cm.exception)
                self.assertEqual(cm.exception.candidates, [BOB_CANDIDATE],
                                 cm.exception)

    def test_send_message_oneshot_push_only_refused(self):
        payload, is_err = wand_trusted_send.call(
            "send_message", {"recipient": "Bob", "text": "hello"},
            self.settings(skip=True), now=NOW0)
        self.assertTrue(is_err, payload)
        self.assertEqual(payload["code"], "recipient_unverified_name", payload)
        self.assertEqual(payload["candidates"], [BOB_CANDIDATE], payload)
        self.assertEqual(self.journal_files(), [])
        self.assertEqual(self.daemon.connections, 0)

    def test_send_by_draft_self_chosen_only_refused_no_intent(self):
        # A draft whose only matched fields are self-chosen (e.g. written
        # before this rule, or hand-crafted) must not bypass the stop via
        # the {draft_id, text_sha256} send form.
        draft_id = "a" * 32
        rec = self.make_draft_record(draft_id=draft_id, jid=PUSH_JID,
                                     matched_fields=["push_name"])
        self.write_record("draft-" + draft_id + ".json", rec)
        payload, is_err = self.call(
            "send_message",
            {"draft_id": draft_id, "text_sha256": rec["text_sha256"]})
        self.assertTrue(is_err, payload)
        self.assertEqual(payload["code"], "recipient_unverified_name", payload)
        self.assertEqual(payload["candidates"],
                         [{"name": "Name " + PUSH_JID, "type": "dm",
                           "jid": PUSH_JID, "matched_on": "push_name"}], payload)
        self.assertNotIn("intent-" + draft_id + ".json", self.journal_files())
        self.assertEqual(self.daemon.connections, 0)

    # --- re-instruction by JID / phone / saved name proceeds -------------
    def test_reinstruction_by_jid_prepares_skip_off(self):
        payload, is_err = self._prepare_real(PUSH_JID, skip=False)
        self.assertFalse(is_err, payload)
        self.assertEqual(payload["recipient"]["jid"], PUSH_JID)
        self.assertEqual(payload["recipient"]["matched_on"], "jid")
        self.assertEqual(len(self.journal_files()), 1)

    def test_reinstruction_by_phone_prepares_skip_off(self):
        payload, is_err = self._prepare_real(PUSH_PHONE, skip=False)
        self.assertFalse(is_err, payload)
        self.assertEqual(payload["recipient"]["jid"], PUSH_JID)
        self.assertEqual(payload["recipient"]["matched_on"], "phone")
        self.assertEqual(len(self.journal_files()), 1)

    def test_reinstruction_by_saved_name_prepares_skip_off(self):
        payload, is_err = self._prepare_real("Bob Full", skip=False)
        self.assertFalse(is_err, payload)
        self.assertEqual(payload["recipient"]["jid"], PUSH_JID)
        self.assertEqual(payload["recipient"]["matched_on"], "full_name")
        self.assertEqual(len(self.journal_files()), 1)

    # --- unaffected matches ----------------------------------------------
    def test_mixed_address_book_and_push_prepares_skip_off(self):
        payload, is_err = self._prepare_real("Dana Full", skip=False)
        self.assertFalse(is_err, payload)
        self.assertEqual(payload["recipient"]["jid"], SAVED_JID)
        self.assertEqual(payload["recipient"]["matched_on"], "full_name")

    def test_group_chat_name_only_prepares_skip_off(self):
        payload, is_err = self._prepare_real("Group Chat Only", skip=False)
        self.assertFalse(is_err, payload)
        self.assertEqual(payload["recipient"]["jid"], GRP_JID)
        self.assertEqual(payload["recipient"]["type"], "group")
        self.assertEqual(payload["recipient"]["matched_on"], "chat_name")


if __name__ == "__main__":
    unittest.main()
