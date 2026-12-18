"""T2 tests for wand_trusted_resolve (spec §5). Synthetic temp WAL stores only.

Test DDL copied verbatim from /private/tmp/wacli-check/internal/store/schema.sql
lines 1-49: chats (lines 1-11), contacts (13-22), groups (24-33),
contact_aliases (44-49). Executor A's private_store is used when present;
a test double with _run_query semantics is installed only while it is absent
(parallel development), so the real opener is preferred automatically.
Executor A's file has since landed (private_store.py), so the real opener
is the one exercised.
"""
import dataclasses
import os
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    import private_store  # noqa: F401
except Exception:  # Executor A not landed yet: faithful double from _run_query.
    import stat as _stat

    _double = types.ModuleType("private_store")

    class _StoreError(Exception):
        pass

    def _check_file(path):
        try:
            info = os.lstat(path)
        except OSError:
            raise _StoreError("private file unavailable")
        if (not _stat.S_ISREG(info.st_mode) or _stat.S_ISLNK(info.st_mode)
                or info.st_nlink != 1 or _stat.S_IMODE(info.st_mode) & 0o077):
            raise _StoreError("private file unavailable")
        try:
            if os.getuid() != info.st_uid:
                raise _StoreError("private file unavailable")
        except AttributeError:
            pass

    def _check_dir(path):
        try:
            info = os.lstat(path)
        except OSError:
            raise _StoreError("private dir unavailable")
        if not _stat.S_ISDIR(info.st_mode) or _stat.S_IMODE(info.st_mode) & 0o077:
            raise _StoreError("private dir unavailable")
        try:
            if os.getuid() != info.st_uid:
                raise _StoreError("private dir unavailable")
        except AttributeError:
            pass

    def _open_ro(store_path, deadline=None):
        store = Path(store_path)
        _check_dir(str(store))
        dbpath = store / "wacli.db"
        _check_file(str(dbpath))
        try:
            with open(str(dbpath), "rb") as fh:
                header = fh.read(20)
        except OSError:
            raise _StoreError("store unavailable")
        if len(header) >= 20 and (header[18] == 2 or header[19] == 2):
            for side in ("-wal", "-shm"):
                _check_file(str(dbpath) + side)

        def _progress():
            if deadline is not None and time.monotonic() > deadline:
                return 1
            return 0

        try:
            conn = sqlite3.connect(dbpath.resolve().as_uri() + "?mode=ro&readonly_shm=1",
                                   uri=True, timeout=2.0, isolation_level=None)
            conn.set_progress_handler(_progress, 1000)
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA busy_timeout=2000")
        except Exception:
            raise _StoreError("store unavailable")
        return conn

    _double.StoreError = _StoreError
    _double.check_private_file = _check_file
    _double.check_private_dir = _check_dir
    _double.open_store_readonly = _open_ro
    sys.modules["private_store"] = _double

import wand_trusted_resolve as wr
from wand_trusted_resolve import Recipient, RecipientError

DDL = """
CREATE TABLE IF NOT EXISTS chats (
    jid TEXT PRIMARY KEY,
    kind TEXT NOT NULL, -- dm|group|broadcast|newsletter|unknown
    name TEXT,
    last_message_ts INTEGER,
    archived INTEGER NOT NULL DEFAULT 0,
    pinned INTEGER NOT NULL DEFAULT 0,
    muted_until INTEGER NOT NULL DEFAULT 0,
    unread INTEGER NOT NULL DEFAULT 0,
    unread_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS contacts (
    jid TEXT PRIMARY KEY,
    phone TEXT,
    push_name TEXT,
    full_name TEXT,
    first_name TEXT,
    business_name TEXT,
    system_name TEXT,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS groups (
    jid TEXT PRIMARY KEY,
    name TEXT,
    owner_jid TEXT,
    created_ts INTEGER,
    is_parent INTEGER NOT NULL DEFAULT 0,
    linked_parent_jid TEXT,
    left_at INTEGER,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS contact_aliases (
    jid TEXT PRIMARY KEY,
    alias TEXT NOT NULL,
    notes TEXT,
    updated_at INTEGER NOT NULL
);
"""

DM1 = "111111111@s.whatsapp.net"
DM2 = "222222222@s.whatsapp.net"
DM3 = "333333333@s.whatsapp.net"
GRP1 = "444444444@g.us"
GRP2 = "555555555-666666666@g.us"
LID1 = "777777777@lid"


class ParseJidTests(unittest.TestCase):
    def test_valid_dm_and_group(self):
        for good in ("12345@s.whatsapp.net", "12345678901234567890@s.whatsapp.net",
                     "1@g.us", "123-456@g.us", "1234567890123456789012345@g.us"):
            with self.subTest(jid=good):
                self.assertEqual(wr.parse_jid(good), good)

    def test_trims_surrounding_whitespace(self):
        self.assertEqual(wr.parse_jid("  12345@s.whatsapp.net  "), "12345@s.whatsapp.net")

    def test_grammar_negatives_unsupported(self):
        bad = [
            "12345:2@s.whatsapp.net",          # device part
            "12345.1@s.whatsapp.net",          # agent/dot part
            "123456789@lid",                   # lid
            "12345@broadcast", "12345@newsletter", "12345@bot",
            "12345@hosted", "12345@hosted.lid", "12345@c.us",
            "12345@S.WHATSAPP.NET",            # uppercase server
            "12345@S.whatsapp.net",
            "12345@G.US",
            "@s.whatsapp.net", "@g.us",        # empty user
            "12345@@s.whatsapp.net", "12345@s.whatsapp.net@evil",  # multiple @
            "1234@s.whatsapp.net",             # DM user <5 digits
            "123456789012345678901@s.whatsapp.net",  # DM user >20 digits
            "123-@g.us", "123--456@g.us", "123:4@g.us",
            "12345 @s.whatsapp.net", "12 345@s.whatsapp.net",
            "12345", "12345@evil.example", "abc@s.whatsapp.net",
        ]
        for jid in bad:
            with self.subTest(jid=jid):
                with self.assertRaises(RecipientError) as cm:
                    wr.parse_jid(jid)
                self.assertEqual(cm.exception.code, "recipient_unsupported")

    def test_blank_and_nonstr_invalid(self):
        for bad in ("", "   ", None, 12345):
            with self.subTest(jid=bad):
                with self.assertRaises(RecipientError) as cm:
                    wr.parse_jid(bad)
                self.assertEqual(cm.exception.code, "recipient_invalid")


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.store = self.root / "store"
        self.store.mkdir(mode=0o700)
        os.chmod(self.store, 0o700)
        os.chmod(self.root, 0o700)
        self.db = self.store / "wacli.db"
        self.writer = sqlite3.connect(str(self.db))
        self.addCleanup(self._close_writer)
        self.writer.execute("PRAGMA journal_mode=WAL")
        self.writer.execute("PRAGMA wal_autocheckpoint=0")
        self.writer.executescript(DDL)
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

    def _exec(self, sql, params=()):
        self.writer.execute(sql, params)
        self.writer.commit()
        self._chmod_all()

    def add_contact(self, jid, phone=None, push=None, full=None, first=None,
                    business=None, system=None):
        self._exec(
            "INSERT INTO contacts(jid,phone,push_name,full_name,first_name,"
            "business_name,system_name,updated_at) VALUES(?,?,?,?,?,?,?,1)",
            (jid, phone, push, full, first, business, system))

    def add_chat(self, jid, kind, name=None):
        self._exec("INSERT INTO chats(jid,kind,name) VALUES(?,?,?)", (jid, kind, name))

    def add_group(self, jid, name=None, left_at=None):
        self._exec("INSERT INTO groups(jid,name,left_at,updated_at) VALUES(?,?,?,1)",
                   (jid, name, left_at))

    def add_alias(self, jid, alias):
        self._exec("INSERT INTO contact_aliases(jid,alias,updated_at) VALUES(?,?,1)",
                   (jid, alias))

    def resolve(self, text, **kw):
        return wr.resolve(self.store, text, **kw)

    def assert_code(self, code, fn, *args, **kw):
        with self.assertRaises(RecipientError) as cm:
            fn(*args, **kw)
        self.assertEqual(cm.exception.code, code, cm.exception)
        return cm.exception


class DirectJidTests(StoreCase):
    def test_dm_jid_via_contact(self):
        self.add_contact(DM1, full="Alice A")
        r = self.resolve(DM1)
        self.assertEqual((r.jid, r.type, r.name), (DM1, "dm", "Alice A"))
        self.assertEqual(r.matched_on, "jid")
        self.assertEqual(r.matched_fields, ("jid",))

    def test_dm_jid_via_dm_chat_only(self):
        self.add_chat(DM1, "dm", "Alice Chat")
        r = self.resolve(DM1)
        self.assertEqual((r.type, r.matched_on), ("dm", "jid"))

    def test_dm_jid_unknown(self):
        err = self.assert_code("recipient_unknown", self.resolve, DM1)
        self.assertEqual(err.candidates, [])

    def test_group_jid_active_groups_only(self):
        self.add_group(GRP1, name="Team Group")
        r = self.resolve(GRP1)
        self.assertEqual((r.jid, r.type, r.name, r.matched_on),
                         (GRP1, "group", "Team Group", "jid"))

    def test_group_jid_left_in_both_tables(self):
        self.add_group(GRP1, name="Old Group", left_at=123)
        self.add_chat(GRP1, "group", "Old Group")
        self.assert_code("left_group", self.resolve, GRP1)

    def test_group_jid_chats_only_unsupported(self):
        self.add_chat(GRP1, "group", "Chat Only Group")
        err = self.assert_code("recipient_unsupported", self.resolve, GRP1)
        self.assertEqual(err.reason, "chats_only_group")

    def test_group_jid_no_rows_unknown(self):
        self.assert_code("recipient_unknown", self.resolve, GRP1)

    def test_resolve_unsupported_jid_before_lookup(self):
        self.add_contact(LID1, full="Lid Person")
        for jid in (LID1, "11111:3@s.whatsapp.net", "11111@S.WHATSAPP.NET",
                    "11111@@s.whatsapp.net"):
            with self.subTest(jid=jid):
                self.assert_code("recipient_unsupported", self.resolve, jid)

    def test_blank_recipient_invalid(self):
        for bad in ("", "   ", None):
            with self.subTest(bad=bad):
                self.assert_code("recipient_invalid", self.resolve, bad)

    def test_check_eligible_mirrors_direct_jid(self):
        self.add_contact(DM1, full="Alice A")
        self.add_chat(DM2, "dm", "Bob Chat")
        self.add_group(GRP1, name="Team", left_at=None)
        self.add_group(GRP2, name="Lefty", left_at=9)
        self.assertEqual(wr.check_eligible(self.store, DM1).matched_on, "jid")
        self.assertEqual(wr.check_eligible(self.store, DM2).type, "dm")
        self.assertEqual(wr.check_eligible(self.store, GRP1).type, "group")
        self.assert_code("left_group", wr.check_eligible, self.store, GRP2)
        self.assert_code("recipient_unknown", wr.check_eligible, self.store,
                         "999999999@s.whatsapp.net")
        self.assert_code("recipient_unsupported", wr.check_eligible, self.store,
                         "999999999@lid")
        self.assert_code("recipient_invalid", wr.check_eligible, self.store, "")

    def test_check_eligible_chats_only_group(self):
        self.add_chat(GRP1, "group", "Chat Only")
        self.assert_code("recipient_unsupported", wr.check_eligible, self.store, GRP1)

    def test_recipient_is_frozen_and_error_shape(self):
        self.add_contact(DM1, full="Alice A")
        r = self.resolve(DM1)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            r.jid = DM2
        err = RecipientError("recipient_unknown", "scan_limit")
        self.assertEqual((err.code, err.reason, err.candidates),
                         ("recipient_unknown", "scan_limit", []))


class PhoneTests(StoreCase):
    def test_phone_via_contacts_phone(self):
        self.add_contact(DM1, phone="+1 234-567-8901", full="Phone Person")
        r = self.resolve("+1 (234) 567-8901")
        self.assertEqual((r.jid, r.type, r.matched_on), (DM1, "dm", "phone"))
        self.assertEqual(r.matched_fields, ("phone",))

    def test_phone_via_direct_jid_candidate(self):
        self.add_chat("12345678901@s.whatsapp.net", "dm", "Direct Phone")
        r = self.resolve("12345678901")
        self.assertEqual(r.jid, "12345678901@s.whatsapp.net")
        self.assertEqual(r.matched_on, "phone")

    def test_phone_dedupes_direct_and_contact(self):
        self.add_contact("12345678901@s.whatsapp.net", phone="12345678901", full="Same")
        r = self.resolve("12345678901")
        self.assertEqual(r.jid, "12345678901@s.whatsapp.net")

    def test_phone_ambiguous_two_contacts(self):
        self.add_contact(DM1, phone="12345678901", full="One")
        self.add_contact(DM2, phone="12345678901", full="Two")
        err = self.assert_code("recipient_ambiguous", self.resolve, "12345678901")
        self.assertEqual([c["jid"] for c in err.candidates], [DM1, DM2])
        for c in err.candidates:
            self.assertEqual(set(c.keys()), {"name", "type", "jid"})

    def test_phone_lid_contact_never_counts(self):
        self.add_contact(LID1, phone="12345678901", full="Lid Phone")
        self.assert_code("recipient_unknown", self.resolve, "12345678901")

    def test_leading_zero_phone_kept_literal(self):
        self.add_contact(DM1, phone="00442079460958", full="Zero")
        self.add_contact(DM2, phone="442079460958", full="NoZero")
        r = self.resolve("0044 20 7946 0958")
        self.assertEqual(r.jid, DM1)

    def test_dotted_phone_is_name_not_phone(self):
        self.add_contact(DM1, phone="2345678901", full="Dotted")
        self.assert_code("recipient_unknown", self.resolve, "234.567.8901")

    def test_too_few_and_too_many_digits_are_names(self):
        self.add_contact(DM1, phone="1234567", full="Short")
        self.add_contact(DM2, phone="1234567890123456", full="Long")
        self.assert_code("recipient_unknown", self.resolve, "1234567")
        self.assert_code("recipient_unknown", self.resolve, "1234567890123456")

    def test_unknown_phone(self):
        self.assert_code("recipient_unknown", self.resolve, "+999999999")


class NameTests(StoreCase):
    def test_unique_dm_full_name_case_and_trim(self):
        self.add_contact(DM1, full="Alice Anderson")
        r = self.resolve("  alice anderson ")
        self.assertEqual((r.jid, r.type, r.matched_on), (DM1, "dm", "full_name"))
        self.assertEqual(set(r.matched_fields), {"full_name"})

    def test_unique_dm_first_name_only(self):
        self.add_contact(DM1, first="Uniquefirst")
        r = self.resolve("uniquefirst")
        self.assertEqual(r.matched_on, "first_name")

    def test_alias_only(self):
        self.add_contact(DM1, full="Alice Anderson")
        self.add_alias(DM1, "Boss Lady")
        r = self.resolve("boss lady")
        self.assertEqual((r.jid, r.matched_on), (DM1, "alias"))

    def test_unique_group_name(self):
        self.add_group(GRP1, name="Weekend Hikers")
        self.add_chat(GRP1, "group", "Weekend Hikers")
        r = self.resolve("weekend hikers")
        self.assertEqual((r.jid, r.type, r.matched_on), (GRP1, "group", "group_name"))
        self.assertEqual(set(r.matched_fields), {"group_name", "chat_name"})

    def test_group_by_chat_name_only(self):
        self.add_group(GRP1, name="Different")
        self.add_chat(GRP1, "group", "Chatty Group")
        r = self.resolve("Chatty Group")
        self.assertEqual(r.matched_on, "chat_name")

    def test_dm_by_chat_name_only(self):
        # Owner decision (val4 F2 Option 2): a DM matched only by its
        # chat name (a self-chosen field) is refused in both modes.
        self.add_chat(DM1, "dm", "Chat Only DM")
        err = self.assert_code("recipient_unverified_name", self.resolve,
                               "chat only dm")
        self.assertEqual(err.candidates,
                         [{"name": "Chat Only DM", "type": "dm", "jid": DM1,
                           "matched_on": "chat_name"}])

    def test_system_and_push_matched_on_system(self):
        self.add_contact(DM1, system="Sys Name", push="Sys Name")
        r = self.resolve("sys name")
        self.assertEqual(r.matched_on, "system_name")
        self.assertIn("push_name", r.matched_fields)

    def test_trust_order_alias_full_chat_push_business(self):
        self.add_contact(DM1, system="Target", full="Target", first="Target",
                         push="Target", business="Target")
        self.add_alias(DM1, "Target")
        self.add_chat(DM1, "dm", "Target")
        r = self.resolve("target")
        self.assertEqual(r.matched_on, "alias")
        self.assertEqual(set(r.matched_fields),
                         {"alias", "system_name", "full_name", "first_name",
                          "chat_name", "push_name", "business_name"})
        self.assertEqual(r.matched_fields[0], "alias")

    def test_trust_order_chat_above_push_and_push_above_business(self):
        self.add_contact(DM2, push="BizTarget", business="BizTarget")
        # Owner decision (val4 F2 Option 2): push/business-only matches
        # are refused in both modes. The trusted address-book field
        # still wins over push/business when present (matched_on).
        err = self.assert_code("recipient_unverified_name", self.resolve,
                               "biztarget")
        self.assertEqual(err.candidates[0]["matched_on"], "push_name")
        self.add_contact(DM1, push="Target", business="Target", full="Target")
        self.add_chat(DM1, "dm", "Target")
        self.assertEqual(self.resolve("target").matched_on, "full_name")

    def test_ambiguous_dm_name_candidates(self):
        self.add_contact(DM2, full="Dup Name")
        self.add_contact(DM1, full="Dup Name")
        err = self.assert_code("recipient_ambiguous", self.resolve, "dup name")
        self.assertEqual(err.candidates, [
            {"name": "Dup Name", "type": "dm", "jid": DM1},
            {"name": "Dup Name", "type": "dm", "jid": DM2},
        ])

    def test_ambiguous_dm_and_group(self):
        self.add_contact(DM1, full="Shared")
        self.add_group(GRP1, name="Shared")
        err = self.assert_code("recipient_ambiguous", self.resolve, "shared")
        self.assertEqual({c["jid"] for c in err.candidates}, {DM1, GRP1})
        self.assertEqual({c["type"] for c in err.candidates}, {"dm", "group"})

    def test_unknown_name_and_null_names(self):
        self.add_contact(DM1)  # all name fields NULL
        self.add_chat(DM2, "dm", None)
        self.assert_code("recipient_unknown", self.resolve, "Nobody Here")

    def test_nfc_composed_input_matches_decomposed_store(self):
        self.add_contact(DM1, full="Cafe\u0301")  # decomposed (e + U+0301) in store
        r = self.resolve("caf\u00e9")                   # composed input (U+00E9)
        self.assertEqual((r.jid, r.matched_on), (DM1, "full_name"))

    def test_nfc_both_spellings_present_is_ambiguous(self):
        self.add_contact(DM1, full="Café")
        self.add_contact(DM2, full="Caf\u00e9")
        err = self.assert_code("recipient_ambiguous", self.resolve, "caf\u00e9")
        self.assertEqual({c["jid"] for c in err.candidates}, {DM1, DM2})

    def test_sharp_s_casefold(self):
        self.add_contact(DM1, full="Straße")
        r = self.resolve("STRASSE")
        self.assertEqual(r.jid, DM1)

    def test_dotted_capital_i_casefold(self):
        self.add_contact(DM1, full="\u0130STANBUL")
        # casefold("İ") is "i̇" (i + combining dot); input uses that form.
        r = self.resolve("i\u0307stanbul")
        self.assertEqual(r.jid, DM1)

    def test_blank_name_values_skipped(self):
        self.add_contact(DM1, full="   ", push="", first=None)
        self.assert_code("recipient_unknown", self.resolve, "   x")

    def test_lid_dm_chat_row_matching_name_not_resolved(self):
        self.add_chat(LID1, "dm", "Lid Chat Name")
        self.assert_code("recipient_unknown", self.resolve, "Lid Chat Name")

    def test_lid_contact_name_not_resolved(self):
        self.add_contact(LID1, full="Lid Contact Name")
        self.assert_code("recipient_unknown", self.resolve, "Lid Contact Name")

    def test_left_group_name_excluded(self):
        self.add_group(GRP1, name="Left Group Name", left_at=5)
        self.add_chat(GRP1, "group", "Left Group Name")
        self.assert_code("recipient_unknown", self.resolve, "Left Group Name")

    def test_chats_only_group_name_not_resolved(self):
        self.add_chat(GRP1, "group", "Ghost Group")
        self.assert_code("recipient_unknown", self.resolve, "Ghost Group")

    def test_group_name_from_active_group_without_chat(self):
        self.add_group(GRP1, name="Solo Group")
        r = self.resolve("solo group")
        self.assertEqual((r.jid, r.matched_on), (GRP1, "group_name"))
        self.assertEqual(set(r.matched_fields), {"group_name"})

    def test_non_dm_chat_kinds_excluded(self):
        self.add_chat("888888888@newsletter", "newsletter", "News Name")
        self.add_chat("999999999@broadcast", "broadcast", "Bc Name")
        self.assert_code("recipient_unknown", self.resolve, "News Name")
        self.assert_code("recipient_unknown", self.resolve, "Bc Name")

    def test_dm_chat_with_wrong_kind_not_eligible(self):
        self.add_chat(DM1, "group", "Wrong Kind")
        self.assert_code("recipient_unknown", self.resolve, "Wrong Kind")
        self.assert_code("recipient_unknown", wr.resolve, self.store, DM1)

    def test_substring_name_does_not_match(self):
        self.add_contact(DM1, full="Alice Anderson")
        self.assert_code("recipient_unknown", self.resolve, "Alice")


class SkipDraftTests(StoreCase):
    def test_push_only_refused_in_skip_mode(self):
        self.add_contact(DM1, push="Pushy")
        err = self.assert_code("recipient_unverified_name", self.resolve,
                               "pushy", skip_draft=True)
        self.assertEqual(err.candidates,
                         [{"name": "Pushy", "type": "dm", "jid": DM1,
                           "matched_on": "push_name"}])
        # Owner decision (val4 F2 Option 2): refused with skip off too.
        err = self.assert_code("recipient_unverified_name", self.resolve,
                               "pushy", skip_draft=False)
        self.assertEqual(err.candidates[0]["matched_on"], "push_name")
        # ... and by default (no skip_draft argument).
        self.assert_code("recipient_unverified_name", self.resolve, "pushy")

    def test_business_and_chat_only_refused_in_skip_mode(self):
        self.add_contact(DM1, business="Bizzy", push="OtherPush")
        self.assert_code("recipient_unverified_name", self.resolve, "bizzy",
                         skip_draft=True)
        self.add_contact(DM2, push="OtherPush")
        self.add_chat(DM2, "dm", "Chatty")
        err = self.assert_code("recipient_unverified_name", self.resolve,
                               "chatty", skip_draft=True)
        # Display name follows _display_name order (push before chat).
        self.assertEqual(err.candidates,
                         [{"name": "OtherPush", "type": "dm", "jid": DM2,
                           "matched_on": "chat_name"}])
        # Both modes (owner decision, val4 F2 Option 2).
        self.assert_code("recipient_unverified_name", self.resolve,
                         "chatty", skip_draft=False)
        self.assert_code("recipient_unverified_name", self.resolve,
                         "bizzy", skip_draft=False)

    def test_mixed_push_and_full_allowed_in_skip_mode(self):
        self.add_contact(DM1, push="Mixed", full="Mixed")
        r = self.resolve("mixed", skip_draft=True)
        self.assertEqual(r.matched_on, "full_name")

    def test_system_and_push_allowed_in_skip_mode(self):
        self.add_contact(DM1, system="SysName", push="SysName")
        r = self.resolve("sysname", skip_draft=True)
        self.assertEqual(r.matched_on, "system_name")

    def test_first_name_and_alias_allowed_in_skip_mode(self):
        self.add_contact(DM1, first="Firsty")
        self.assertEqual(self.resolve("firsty", skip_draft=True).matched_on, "first_name")
        self.add_contact(DM2, full="Someone")
        self.add_alias(DM2, "Ally")
        self.assertEqual(self.resolve("ally", skip_draft=True).matched_on, "alias")

    def test_group_chat_name_only_allowed_in_skip_mode(self):
        # Finding 5 / spec 5.6a: chats.name is self-chosen only for DMs.
        # A group matched solely by its group chat name (groups.name
        # absent/blank) must resolve in skip mode, still as chat_name.
        self.add_group(GRP1, name=None)
        self.add_chat(GRP1, "group", "Chatty Skip Group")
        r = self.resolve("chatty skip group", skip_draft=True)
        self.assertEqual((r.jid, r.type, r.matched_on), (GRP1, "group", "chat_name"))
        self.assertEqual(set(r.matched_fields), {"chat_name"})
        self.assertEqual(self.resolve("chatty skip group").matched_on, "chat_name")

    def test_group_blank_group_name_chat_only_allowed_in_skip_mode(self):
        self.add_group(GRP1, name="   ")
        self.add_chat(GRP1, "group", "Blank Group Chat")
        r = self.resolve("blank group chat", skip_draft=True)
        self.assertEqual((r.jid, r.matched_on), (GRP1, "chat_name"))

    def test_dm_chat_name_only_refused_in_skip_mode(self):
        self.add_chat(DM1, "dm", "Dm Chat Only")
        err = self.assert_code("recipient_unverified_name", self.resolve,
                               "dm chat only", skip_draft=True)
        self.assertEqual(err.candidates,
                         [{"name": "Dm Chat Only", "type": "dm", "jid": DM1,
                           "matched_on": "chat_name"}])
        # Owner decision (val4 F2 Option 2): refused with skip off too.
        self.assert_code("recipient_unverified_name", self.resolve,
                         "dm chat only", skip_draft=False)

    def test_group_name_allowed_in_skip_mode(self):
        self.add_group(GRP1, name="Skip Group")
        self.assertEqual(self.resolve("skip group", skip_draft=True).matched_on,
                         "group_name")

    def test_jid_and_phone_allowed_in_skip_mode(self):
        self.add_contact(DM1, phone="12345678901", push="Pushy")
        self.assertEqual(self.resolve(DM1, skip_draft=True).matched_on, "jid")
        self.assertEqual(self.resolve("12345678901", skip_draft=True).matched_on, "phone")

    def test_skip_unverified_beats_nothing_when_ambiguous(self):
        # Two push-only JIDs: ambiguity is reported (owner can disambiguate).
        self.add_contact(DM1, push="Twin")
        self.add_contact(DM2, push="Twin")
        err = self.assert_code("recipient_ambiguous", self.resolve, "twin",
                               skip_draft=True)
        self.assertEqual(len(err.candidates), 2)


class ScanLimitTests(StoreCase):
    def test_scan_limit_unknown(self):
        # One JID with >50000 non-blank (jid, field) values is impossible at
        # 5 scanned name fields per contact, so 11000 contacts = 55000 values > 50000 cap.
        rows = []
        for i in range(11000):
            jid = "%d@s.whatsapp.net" % (100000000 + i)
            rows.append((jid, "f%d" % i, "p%d" % i, "n%d" % i, "fi%d" % i,
                         "b%d" % i, "s%d" % i))
        with self.writer:
            self.writer.executemany(
                "INSERT INTO contacts(jid,phone,push_name,full_name,first_name,"
                "business_name,system_name,updated_at) VALUES(?,?,?,?,?,?,?,1)", rows)
        self._chmod_all()
        err = self.assert_code("recipient_unknown", self.resolve, "no-such-person-zzz")
        self.assertEqual(err.reason, "scan_limit")

    def test_scan_limit_not_triggered_under_cap(self):
        self.add_contact(DM1, full="Near Cap Person")
        err = self.assert_code("recipient_unknown", self.resolve, "absent-person")
        self.assertNotEqual(err.reason, "scan_limit")


class StoreFailureTests(StoreCase):
    def test_uncheckpointed_wal_contact_resolves(self):
        self.add_contact(DM1, full="Wal Person")
        wal = Path(str(self.db) + "-wal")
        self.assertTrue(wal.exists() and wal.stat().st_size > 0,
                        "expected an uncheckpointed WAL frame")
        r = self.resolve("wal person")
        self.assertEqual(r.jid, DM1)
        r2 = self.resolve(DM1)
        self.assertEqual(r2.matched_on, "jid")

    def test_missing_sidecars_fail_closed_when_wal_mode(self):
        self.add_contact(DM1, full="Wal Person")
        for suffix in ("-wal", "-shm"):
            p = Path(str(self.db) + suffix)
            if p.exists():
                p.unlink()
        err = self.assert_code("store_unavailable", self.resolve, "wal person")
        self.assertEqual(err.candidates, [])

    def test_nonprivate_wal_fail_closed(self):
        self.add_contact(DM1, full="Wal Person")
        os.chmod(str(self.db) + "-wal", 0o644)
        self.assert_code("store_unavailable", self.resolve, "wal person")
        os.chmod(str(self.db) + "-wal", 0o600)
        self.assertEqual(self.resolve("wal person").jid, DM1)

    def test_nonprivate_db_fail_closed(self):
        self.add_contact(DM1, full="Wal Person")
        os.chmod(str(self.db), 0o644)
        self.assert_code("store_unavailable", self.resolve, "wal person")
        os.chmod(str(self.db), 0o600)

    def test_nonprivate_store_dir_fail_closed(self):
        self.add_contact(DM1, full="Wal Person")
        os.chmod(str(self.store), 0o755)
        self.assert_code("store_unavailable", self.resolve, "wal person")
        os.chmod(str(self.store), 0o700)

    def test_missing_store_fail_closed(self):
        self.assert_code("store_unavailable", wr.resolve, self.root / "nope",
                         "anyone")

    def test_deadline_exceeded_is_store_unavailable(self):
        self.add_contact(DM1, full="Wal Person")
        past = time.monotonic() - 1.0
        self.assert_code("store_unavailable", self.resolve, "wal person",
                         deadline=past)

    def test_check_eligible_store_unavailable(self):
        os.chmod(str(self.db), 0o644)
        self.assert_code("store_unavailable", wr.check_eligible, self.store, DM1)
        os.chmod(str(self.db), 0o600)


class CandidateDisplayNameTests(StoreCase):
    def test_ambiguous_candidate_names_fall_back(self):
        self.add_contact(DM1, push="Fallback Push")
        self.add_contact(DM2, full="Fallback Push")  # both match "fallback push"? push vs full
        err = self.assert_code("recipient_ambiguous", self.resolve, "fallback push")
        by_jid = {c["jid"]: c for c in err.candidates}
        self.assertEqual(set(by_jid), {DM1, DM2})
        self.assertEqual(by_jid[DM2]["name"], "Fallback Push")
        self.assertTrue(by_jid[DM1]["name"])  # some non-empty display name

    def test_group_candidate_name_from_group_or_chat(self):
        self.add_group(GRP1, name=None)
        self.add_chat(GRP1, "group", "Chat Display")
        self.add_contact(DM1, full="Chat Display")
        err = self.assert_code("recipient_ambiguous", self.resolve, "chat display")
        by_jid = {c["jid"]: c for c in err.candidates}
        self.assertEqual(by_jid[GRP1]["name"], "Chat Display")
        self.assertEqual(by_jid[GRP1]["type"], "group")


if __name__ == "__main__":
    unittest.main()
