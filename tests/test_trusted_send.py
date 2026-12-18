"""T3/T4/T5/T6: trusted send tools, journal, daemon outcome classification.

Uses a fake resolver (injectable via wand_trusted_send.call(resolve=...))
and a fake AF_UNIX daemon on a short /tmp path; never the real socket.
"""
import hashlib
import json
import os
import secrets
import socket
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import agent_config
import wand_trusted_send
from wand_trusted_resolve import Recipient, RecipientError, parse_jid

DM_JID = "12345678901@s.whatsapp.net"
GROUP_JID = "123456789001@g.us"
MESSAGE_ID_OK = "A" * 20
NOW0 = 1730000000.0


def _sha_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _record_sha(rec):
    core = {k: rec[k] for k in ("draft_id", "jid", "type", "text_sha256",
                                "created_at", "expires_at")}
    raw = json.dumps(core, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


# ---------------------------------------------------------------- fake resolver
class FakeResolver:
    """Injectable resolver mimicking wand_trusted_resolve.resolve/check_eligible."""
    def __init__(self):
        self.eligible = {}   # jid -> bool / RecipientError code str
        self.resolve_map = {}  # recipient text -> Recipient or RecipientError
        self.calls = []

    def resolve(self, store_path, recipient, *, skip_draft=False, deadline=None):
        self.calls.append(("resolve", recipient, skip_draft, deadline))
        outcome = self.resolve_map.get(recipient)
        if isinstance(outcome, Exception):
            raise outcome
        if outcome is not None:
            return outcome
        # default: direct JID passes through
        jid = parse_jid(recipient)
        return Recipient(jid=jid, type="group" if jid.endswith("@g.us") else "dm",
                         name="Name " + jid, matched_on="jid",
                         matched_fields=("jid",))

    def check_eligible(self, store_path, jid, *, deadline=None):
        self.calls.append(("check_eligible", jid, deadline))
        v = self.eligible.get(jid, True)
        if isinstance(v, Exception):
            raise v
        if v is True:
            return Recipient(jid=jid, type="group" if jid.endswith("@g.us") else "dm",
                             name="Name " + jid, matched_on="jid",
                             matched_fields=("jid",))
        raise RecipientError(str(v), str(v))


# ---------------------------------------------------------------- fake daemon
class FakeDaemon:
    """Thread AF_UNIX server: records requests + connection count."""
    def __init__(self, base):
        self.dir = tempfile.mkdtemp(dir="/tmp", prefix="wd-")
        self.path = os.path.join(self.dir, "s.sock")
        self.requests = []          # parsed request dicts (in order)
        self.raw_requests = []      # raw bytes
        self.connections = 0
        self._lock = threading.Lock()
        self._handler = None        # fn(conn, request_dict|None) -> bytes|None
        self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._srv.bind(self.path)
        os.chmod(self.path, 0o600)
        self._srv.listen(16)
        self._srv.settimeout(0.2)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self):
        self._thread.start()
        return self

    def set_handler(self, fn):
        with self._lock:
            self._handler = fn

    def _loop(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._lock:
                self.connections += 1
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn):
        try:
            conn.settimeout(10)
            data = b""
            try:
                while True:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                    try:
                        json.loads(data.decode("utf-8"))
                        break
                    except ValueError:
                        continue
            except OSError:
                data = data
            with self._lock:
                self.raw_requests.append(data)
                parsed = None
                try:
                    parsed = json.loads(data.decode("utf-8"))
                except Exception:
                    parsed = None
                self.requests.append(parsed)
                fn = self._handler
            if fn is None:
                reply = {"ok": True, "sent": True, "id": MESSAGE_ID_OK,
                         "to": DM_JID}
            else:
                reply = fn(conn, parsed)
            if reply is not None:
                if isinstance(reply, bytes):
                    conn.sendall(reply)
                else:
                    conn.sendall(json.dumps(reply).encode("utf-8"))
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def close(self):
        self._stop.set()
        try:
            self._srv.close()
        except Exception:
            pass
        try:
            self._thread.join(timeout=2)
        except Exception:
            pass
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    # handler helpers -------------------------------------------------------
    def ok_reply(self, to=DM_JID, mid=MESSAGE_ID_OK, **extra):
        def h(conn, req):
            r = {"ok": True, "sent": True, "id": mid, "to": to}
            r.update(extra)
            return r
        return h

    def err_reply(self, error):
        def h(conn, req):
            return {"ok": False, "error": error}
        return h


def ok_handler(to=DM_JID, mid=MESSAGE_ID_OK, **extra):
    def h(conn, req):
        r = {"ok": True, "sent": True, "id": mid, "to": to}
        r.update(extra)
        return r
    return h


def err_handler(error):
    def h(conn, req):
        return {"ok": False, "error": error}
    return h


# ---------------------------------------------------------------- fixture
class TrustedCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(dir="/tmp", prefix="wc-")
        self.root = Path(self.tmp)
        self.store = self.root / "store"
        self.store.mkdir(mode=0o700)
        os.chmod(self.store, 0o700)
        self.journal_dir = self.store / "journal"
        self.journal_dir.mkdir(mode=0o700)
        os.chmod(self.journal_dir, 0o700)
        self.daemon = FakeDaemon(self.tmp).start()
        # place fake socket at <store>/.send.sock (the path call() dials)
        os.rename(self.daemon.path, str(self.store / ".send.sock"))
        self.daemon.path = str(self.store / ".send.sock")
        self.resolver = FakeResolver()
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            self.daemon.close()
        except Exception:
            pass
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def settings(self, skip=False):
        return agent_config.Settings(
            store=self.store, wacli="/usr/bin/true",
            allowlist=self.store / "scope.json", allowlist_sha256="0" * 64,
            monitoring_dir=self.store, acknowledgment_owner="primary",
            trusted_session=agent_config.TrustedSession(
                enabled=True, host_uuid_sha256="0" * 64,
                journal_dir=self.journal_dir, skip_draft=skip))

    def call(self, name, args, settings=None, now=NOW0):
        return wand_trusted_send.call(name, args, settings or self.settings(),
                                       now=now, resolve=self.resolver)

    def prepare(self, recipient=DM_JID, text="hello world", now=NOW0, settings=None):
        payload, is_err = self.call("prepare_message",
                                    {"recipient": recipient, "text": text},
                                    settings=settings, now=now)
        return payload, is_err

    def journal_files(self):
        return sorted(p.name for p in self.journal_dir.iterdir())

    def read_record(self, name):
        return json.loads((self.journal_dir / name).read_text(encoding="utf-8"))

    def write_record(self, name, record, mode=0o600):
        p = self.journal_dir / name
        p.write_text(json.dumps(record, sort_keys=True), encoding="utf-8")
        p.chmod(mode)
        return p

    def make_draft_record(self, draft_id=None, jid=DM_JID, typ="dm",
                          text="hello world", created=int(NOW0), **over):
        draft_id = draft_id or secrets.token_hex(16)
        rec = {"draft_id": draft_id, "jid": jid, "type": typ,
               "name": "Name " + jid, "text": text,
               "text_sha256": _sha_text(text),
               "created_at": created, "expires_at": created + 900,
               "matched_fields": ["jid"]}
        rec["record_sha256"] = _record_sha(rec)
        rec.update(over)
        if "text_sha256" in over or "text" in over:
            rec["record_sha256"] = _record_sha(rec)
        return rec

    def prepare_ok(self, recipient=DM_JID, text="hello world", now=NOW0, settings=None):
        payload, is_err = self.prepare(recipient, text, now=now, settings=settings)
        self.assertFalse(is_err, payload)
        self.assertIn("draft_id", payload)
        return payload


# ================================================================= T6/T3 args
class ArgTests(TrustedCase):
    def test_prepare_missing_args_rejected_no_write(self):
        for args in ({}, {"recipient": DM_JID}, {"text": "hi"},
                     {"recipient": DM_JID, "text": "hi", "extra": 1},
                     {"recipient": DM_JID, "text": "hi", "approve": True},
                     {"recipient": 5, "text": "hi"},
                     {"recipient": DM_JID, "text": 5},
                     "notadict", None, []):
            payload, is_err = self.call("prepare_message", args)
            self.assertTrue(is_err, (args, payload))
            self.assertEqual(payload["status"], "rejected")
            self.assertEqual(payload["code"], "invalid_arguments")
            self.assertEqual(set(payload), {"status", "code", "reason"})
            self.assertTrue(payload["reason"])
        self.assertEqual(self.journal_files(), [])

    def test_prepare_invalid_text(self):
        for text in ("", "   ", "a\0b", "x" * 4001, "é" * 2001):
            payload, is_err = self.call("prepare_message",
                                        {"recipient": DM_JID, "text": text})
            self.assertTrue(is_err, (text[:10], payload))
            self.assertEqual(payload["code"], "invalid_text")
            self.assertEqual(set(payload), {"status", "code", "reason"})
        self.assertEqual(self.journal_files(), [])
        self.assertEqual(self.daemon.connections, 0)

    def test_prepare_text_exactly_4000_bytes_ok(self):
        payload, is_err = self.call("prepare_message",
                                    {"recipient": DM_JID, "text": "x" * 4000})
        self.assertFalse(is_err, payload)
        self.assertEqual(payload["text"], "x" * 4000)

    def test_unknown_tool_rejected(self):
        payload, is_err = self.call("no_such_tool", {})
        self.assertTrue(is_err)
        self.assertEqual(payload["code"], "invalid_arguments")

    def test_send_mixed_and_extra_args_rejected(self):
        p = self.prepare_ok()
        did = p["draft_id"]
        variants = (
            {"draft_id": did, "text_sha256": p["text_sha256"], "recipient": DM_JID},
            {"draft_id": did, "text_sha256": p["text_sha256"], "approve": True},
            {"draft_id": did},
            {"text_sha256": p["text_sha256"]},
            {"draft_id": did, "text_sha256": p["text_sha256"], "text": "hi"},
            {},
            {"recipient": DM_JID},
            {"recipient": DM_JID, "text": "hi", "draft_id": did},
            "junk", None,
            {"draft_id": did, "text_sha256": 5},
        )
        for args in variants:
            payload, is_err = self.call("send_message", args)
            self.assertTrue(is_err, (args, payload))
            self.assertEqual(payload["code"], "invalid_arguments", (args, payload))
        # no intent written, no connect
        self.assertNotIn("intent-" + did + ".json", self.journal_files())
        self.assertEqual(self.daemon.connections, 0)

    def test_status_bad_args(self):
        for args in ({}, {"draft_id": "x", "extra": 1}, "junk", None):
            payload, is_err = self.call("message_status", args)
            self.assertTrue(is_err, (args, payload))
            self.assertEqual(payload["code"], "invalid_arguments")
        payload, is_err = self.call("message_status", {"draft_id": 5})
        self.assertTrue(is_err, payload)
        self.assertEqual(payload["code"], "invalid_draft_id")

    def test_traversal_ids_rejected_without_file_access(self):
        bad = ["../x", "/abs", "A" * 32, "a" * 31, "a" * 33, "", "g" * 32,
               "a" * 32 + "/x", ".." + "a" * 30, " " + "a" * 32]
        # plant a sentinel that a traversal bug might touch
        sentinel = self.root / "sentinel.txt"
        sentinel.write_text("keep")
        for bid in bad:
            for name, args in (
                    ("message_status", {"draft_id": bid}),
                    ("send_message", {"draft_id": bid, "text_sha256": "0" * 64})):
                payload, is_err = self.call(name, args)
                self.assertTrue(is_err, (name, bid, payload))
                self.assertEqual(payload["code"], "invalid_draft_id", (name, bid, payload))
        self.assertEqual(sentinel.read_text(), "keep")
        self.assertEqual(self.journal_files(), [])
        self.assertEqual(self.daemon.connections, 0)


# ================================================================= prepare
class PrepareTests(TrustedCase):
    def test_prepare_happy_dm(self):
        payload, is_err = self.prepare()
        self.assertFalse(is_err, payload)
        self.assertEqual(payload["recipient"], {"jid": DM_JID, "type": "dm",
                                                "name": "Name " + DM_JID,
                                                "matched_on": "jid"})
        self.assertEqual(payload["text"], "hello world")
        self.assertEqual(payload["text_sha256"], _sha_text("hello world"))
        self.assertEqual(payload["expires_at"], int(NOW0) + 900)
        self.assertEqual(payload["link_previews"], "disabled")
        self.assertEqual(set(payload), {"draft_id", "recipient", "text",
                                        "text_sha256", "expires_at",
                                        "link_previews"})
        self.assertNotIn("matched_on", payload)
        self.assertRegex(payload["draft_id"], r"^[a-f0-9]{32}$")
        self.assertEqual(self.daemon.connections, 0)
        rec = self.read_record("draft-" + payload["draft_id"] + ".json")
        self.assertEqual(rec["matched_fields"], ["jid"])
        self.assertEqual(rec["record_sha256"], _record_sha(rec))
        self.assertEqual(rec["created_at"], int(NOW0))
        self.assertEqual(rec["expires_at"], int(NOW0) + 900)
        self.assertEqual(set(rec), {"draft_id", "jid", "type", "name", "text",
                                    "text_sha256", "created_at", "expires_at",
                                    "matched_fields", "record_sha256"})

    def test_prepare_matched_on_and_fields(self):
        rec = Recipient(jid=DM_JID, type="dm", name="Bob Smith",
                        matched_on="system_name",
                        matched_fields=("system_name", "push_name"))
        self.resolver.resolve_map["Bob Smith"] = rec
        payload, is_err = self.prepare(recipient="Bob Smith")
        self.assertFalse(is_err, payload)
        self.assertEqual(set(payload), {"draft_id", "recipient", "text",
                                        "text_sha256", "expires_at",
                                        "link_previews"})
        self.assertNotIn("matched_on", payload)
        self.assertEqual(payload["recipient"],
                         {"jid": DM_JID, "type": "dm", "name": "Bob Smith",
                          "matched_on": "system_name"})
        draft = self.read_record("draft-" + payload["draft_id"] + ".json")
        self.assertEqual(draft["matched_fields"], ["system_name", "push_name"])

    def test_prepare_group(self):
        payload, is_err = self.prepare(recipient=GROUP_JID)
        self.assertFalse(is_err, payload)
        self.assertEqual(payload["recipient"]["type"], "group")

    def test_prepare_ambiguous_exact_keys_candidates(self):
        cands = [{"name": "A", "type": "dm", "jid": DM_JID},
                 {"name": "B", "type": "dm", "jid": "987@s.whatsapp.net"}]
        self.resolver.resolve_map["Sam"] = RecipientError("recipient_ambiguous", "ambiguous", cands)
        payload, is_err = self.prepare(recipient="Sam")
        self.assertTrue(is_err)
        self.assertEqual(payload["status"], "rejected")
        self.assertEqual(payload["code"], "recipient_ambiguous")
        self.assertEqual(payload["candidates"], cands)
        self.assertEqual(set(payload), {"status", "code", "reason", "candidates"})
        self.assertEqual(self.journal_files(), [])

    def test_prepare_recipient_errors_no_draft(self):
        cand = {"name": "Who Person", "type": "dm", "jid": DM_JID,
                "matched_on": "push_name"}
        for code in ("recipient_unknown", "recipient_unsupported",
                     "recipient_invalid", "recipient_unverified_name",
                     "left_group", "store_unavailable"):
            # Owner decision (val4 F2 Option 2): the unverified
            # rejection carries its candidate; the other codes do not.
            cands = [cand] if code == "recipient_unverified_name" else None
            self.resolver.resolve_map["Who"] = RecipientError(
                code, "why", cands)
            payload, is_err = self.prepare(recipient="Who")
            self.assertTrue(is_err, payload)
            self.assertEqual(payload["code"], code, payload)
            if code == "recipient_unverified_name":
                self.assertEqual(set(payload),
                                 {"status", "code", "reason", "candidates"})
                self.assertEqual(payload["candidates"], [cand])
            else:
                self.assertEqual(set(payload), {"status", "code", "reason"})
        self.assertEqual(self.journal_files(), [])

    def test_prepare_skip_unverified_passed_through(self):
        # val3 F2 / triage option (a): prepare_message passes
        # skip_mode=skip_draft read the same way as send_message, so with
        # skip_draft on a self-chosen-name-only recipient is refused at
        # prepare (recipient_unverified_name), exactly as the one-shot
        # send form refuses it (TS-PLAN 5.6a; RUNBOOK:151 and
        # ARCHITECTURE:78: "DM chat names are treated as unverified in
        # skip mode"). Before the fix this passed False and drafted.
        self.resolver.resolve_map["Pushy"] = RecipientError("recipient_unverified_name", "x")
        payload, is_err = self.call("prepare_message",
                                    {"recipient": "Pushy", "text": "hi"},
                                    settings=self.settings(skip=True))
        self.assertTrue(is_err)
        self.assertEqual(payload["code"], "recipient_unverified_name")
        self.assertTrue(any(c[:3] == ("resolve", "Pushy", True) for c in self.resolver.calls), self.resolver.calls)
        self.assertFalse(any(c[:3] == ("resolve", "Pushy", False) for c in self.resolver.calls), self.resolver.calls)
        self.assertEqual(self.journal_files(), [])
        # and via the skip form the flag is True
        self.resolver.calls.clear()
        payload, is_err = self.call("send_message",
                                    {"recipient": "Pushy", "text": "hi"},
                                    settings=self.settings(skip=True))
        self.assertTrue(is_err)
        self.assertTrue(any(c[:3] == ("resolve", "Pushy", True) for c in self.resolver.calls), self.resolver.calls)

    def test_prepare_skip_off_unverified_still_passes_flag_false(self):
        # Owner decision (val4 F2 Option 2) supersedes the val3 F2
        # companion above: prepare_message now resolves with
        # skip_mode=True in BOTH modes, so a push-name-only recipient
        # is refused with its candidate even with skip_draft off, and
        # no draft is written. (Name kept for traceability.)
        cand = {"name": "Pushy Person", "type": "dm", "jid": DM_JID,
                "matched_on": "push_name"}
        self.resolver.resolve_map["Pushy"] = RecipientError(
            "recipient_unverified_name", "x", [cand])
        payload, is_err = self.call("prepare_message",
                                    {"recipient": "Pushy", "text": "hi"},
                                    settings=self.settings(skip=False))
        self.assertTrue(is_err, payload)
        self.assertEqual(payload["code"], "recipient_unverified_name")
        self.assertEqual(payload["candidates"], [cand])
        self.assertTrue(any(c[:3] == ("resolve", "Pushy", True) for c in self.resolver.calls), self.resolver.calls)
        self.assertFalse(any(c[:3] == ("resolve", "Pushy", False) for c in self.resolver.calls), self.resolver.calls)
        self.assertEqual(self.journal_files(), [])


# ================================================================= send happy / duplicate / intent
class SendHappyTests(TrustedCase):
    def test_send_accepted_and_full_request(self):
        self.daemon.set_handler(ok_handler(to=DM_JID))
        p = self.prepare_ok()
        payload, is_err = self.call("send_message",
                                    {"draft_id": p["draft_id"],
                                     "text_sha256": p["text_sha256"]})
        self.assertFalse(is_err, payload)
        self.assertEqual(payload["status"], "accepted")
        self.assertEqual(payload["draft_id"], p["draft_id"])
        self.assertEqual(payload["message_id"], MESSAGE_ID_OK)
        self.assertEqual(payload["to"], DM_JID)
        self.assertEqual(payload["meaning"],
                         "WhatsApp server accepted; delivery/read not verified")
        self.assertEqual(set(payload), {"status", "draft_id", "message_id", "to",
                                        "meaning"})
        self.assertEqual(self.daemon.connections, 1)
        req = self.daemon.requests[0]
        self.assertEqual(req, {"version": 1, "kind": "text", "to": DM_JID,
                               "message": "hello world", "no_preview": True,
                               "timeout_ms": 60000,
                               "deadline_unix_ms": int(NOW0 * 1000) + 60000,
                               "post_send_wait_ms": 2000})
        # journal records
        self.assertIn("intent-" + p["draft_id"] + ".json", self.journal_files())
        self.assertIn("result-" + p["draft_id"] + ".json", self.journal_files())
        intent = self.read_record("intent-" + p["draft_id"] + ".json")
        self.assertEqual(set(intent), {"draft_id", "jid", "type", "text_sha256",
                                       "created_at"})
        self.assertNotIn("text", intent)
        result = self.read_record("result-" + p["draft_id"] + ".json")
        self.assertEqual(result["outcome"], "accepted")
        self.assertEqual(result["message_id"], MESSAGE_ID_OK)

    def test_duplicate_send_returns_cached_no_connect(self):
        self.daemon.set_handler(ok_handler(to=DM_JID))
        p = self.prepare_ok()
        args = {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]}
        first, _ = self.call("send_message", args)
        second, is_err = self.call("send_message", args)
        self.assertFalse(is_err)
        self.assertEqual(second, first)
        self.assertNotIn("journal_warning", second)
        self.assertEqual(self.daemon.connections, 1)

    def test_duplicate_after_sweep_returns_outcome(self):
        self.daemon.set_handler(ok_handler(to=DM_JID))
        p = self.prepare_ok()
        args = {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]}
        first, _ = self.call("send_message", args)
        # simulate sweep unlinking the draft (result kept)
        os.unlink(self.journal_dir / ("draft-" + p["draft_id"] + ".json"))
        second, is_err = self.call("send_message", args)
        self.assertFalse(is_err)
        self.assertEqual(second["status"], "accepted")
        self.assertEqual(second["message_id"], MESSAGE_ID_OK)
        self.assertEqual(self.daemon.connections, 1)

    def test_crash_between_intent_and_result_uncertain_no_connect(self):
        p = self.prepare_ok()
        rec = self.read_record("draft-" + p["draft_id"] + ".json")
        self.write_record("intent-" + p["draft_id"] + ".json",
                          {"draft_id": p["draft_id"], "jid": rec["jid"],
                           "type": rec["type"], "text_sha256": rec["text_sha256"],
                           "created_at": int(NOW0)})
        payload, is_err = self.call("send_message",
                                    {"draft_id": p["draft_id"],
                                     "text_sha256": p["text_sha256"]})
        self.assertFalse(is_err, payload)
        self.assertEqual(payload, {"status": "uncertain", "draft_id": p["draft_id"]})
        self.assertEqual(self.daemon.connections, 0)

    def test_intent_only_duplicate_exact_shape(self):
        # §8.1: intent-only -> {status:"uncertain", draft_id} exactly
        p = self.prepare_ok()
        rec = self.read_record("draft-" + p["draft_id"] + ".json")
        self.write_record("intent-" + p["draft_id"] + ".json",
                          {"draft_id": p["draft_id"], "jid": rec["jid"],
                           "type": rec["type"], "text_sha256": rec["text_sha256"],
                           "created_at": int(NOW0)})
        payload, _ = self.call("send_message",
                               {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        self.assertEqual(set(payload), {"status", "draft_id"})

    def test_send_after_result_never_rechecks_sha(self):
        # §8.1 result lookup precedes draft checks: wrong sha still returns cached
        self.daemon.set_handler(ok_handler(to=DM_JID))
        p = self.prepare_ok()
        self.call("send_message", {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        payload, is_err = self.call("send_message",
                                    {"draft_id": p["draft_id"], "text_sha256": "0" * 64})
        self.assertFalse(is_err, payload)
        self.assertEqual(payload["status"], "accepted")
        self.assertEqual(self.daemon.connections, 1)


# ================================================================= pre-intent rejections
class PreIntentTests(TrustedCase):
    def test_wrong_sha_rejected_no_intent_no_connect_then_retry_ok(self):
        self.daemon.set_handler(ok_handler(to=DM_JID))
        p = self.prepare_ok()
        payload, is_err = self.call("send_message",
                                    {"draft_id": p["draft_id"], "text_sha256": "0" * 64})
        self.assertTrue(is_err)
        self.assertEqual(payload["code"], "draft_sha_mismatch")
        self.assertEqual(payload.get("draft_id"), p["draft_id"])
        self.assertEqual(set(payload), {"status", "code", "reason", "draft_id"})
        self.assertEqual(self.journal_files(), ["draft-" + p["draft_id"] + ".json"])
        self.assertEqual(self.daemon.connections, 0)
        # corrected retry succeeds (draft still usable)
        payload2, is_err2 = self.call("send_message",
                                      {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        self.assertFalse(is_err2, payload2)
        self.assertEqual(payload2["status"], "accepted")

    def test_tampered_text_sha_rejected(self):
        p = self.prepare_ok()
        path = self.journal_dir / ("draft-" + p["draft_id"] + ".json")
        rec = self.read_record(path.name)
        rec["text"] = "tampered"
        # text_sha256 left stale -> recomputed mismatch
        self.write_record(path.name, rec)
        payload, is_err = self.call("send_message",
                                    {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        self.assertTrue(is_err)
        self.assertEqual(payload["code"], "draft_sha_mismatch")
        self.assertEqual(self.daemon.connections, 0)

    def test_tampered_jid_rejected_record_sha(self):
        p = self.prepare_ok()
        path = self.journal_dir / ("draft-" + p["draft_id"] + ".json")
        rec = self.read_record(path.name)
        rec["jid"] = GROUP_JID
        self.write_record(path.name, rec)
        payload, is_err = self.call("send_message",
                                    {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        self.assertTrue(is_err, payload)
        self.assertEqual(payload["code"], "draft_invalid")
        self.assertEqual(self.daemon.connections, 0)

    def test_consistent_expiry_tamper_rejected(self):
        # attacker recomputes record_sha256 with created+expires shifted consistently
        # but expires != created+900 must still fail draft_invalid
        p = self.prepare_ok()
        path = self.journal_dir / ("draft-" + p["draft_id"] + ".json")
        rec = self.read_record(path.name)
        rec["expires_at"] = rec["created_at"] + 12345
        rec["record_sha256"] = _record_sha(rec)
        self.write_record(path.name, rec)
        payload, is_err = self.call("send_message",
                                    {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        self.assertTrue(is_err, payload)
        self.assertEqual(payload["code"], "draft_invalid")

    def test_future_created_rejected(self):
        rec = self.make_draft_record(created=int(NOW0) + 3600)
        self.write_record("draft-" + rec["draft_id"] + ".json", rec)
        payload, is_err = self.call("send_message",
                                    {"draft_id": rec["draft_id"],
                                     "text_sha256": rec["text_sha256"]},
                                    now=NOW0)
        self.assertTrue(is_err, payload)
        self.assertEqual(payload["code"], "draft_invalid")

    def test_expired_draft_rejected(self):
        p = self.prepare_ok()
        payload, is_err = self.call("send_message",
                                    {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]},
                                    now=NOW0 + 901)
        self.assertTrue(is_err, payload)
        self.assertEqual(payload["code"], "draft_expired")
        self.assertEqual(payload.get("draft_id"), p["draft_id"])
        self.assertEqual(self.daemon.connections, 0)
        self.assertNotIn("intent-" + p["draft_id"] + ".json", self.journal_files())

    def test_missing_draft_draft_not_found(self):
        did = secrets.token_hex(16)
        payload, is_err = self.call("send_message",
                                    {"draft_id": did, "text_sha256": "0" * 64})
        self.assertTrue(is_err)
        self.assertEqual(payload["code"], "draft_not_found")
        self.assertEqual(payload.get("draft_id"), did)

    def test_matched_fields_tamper_draft_invalid(self):
        for bad in ("jid", ["bogus"], [], ["jid", "bogus"], [5], None, 5):
            rec = self.make_draft_record()
            rec["matched_fields"] = bad
            rec["record_sha256"] = _record_sha(rec)
            self.write_record("draft-" + rec["draft_id"] + ".json", rec)
            payload, is_err = self.call("send_message",
                                        {"draft_id": rec["draft_id"],
                                         "text_sha256": rec["text_sha256"]})
            self.assertTrue(is_err, (bad, payload))
            self.assertEqual(payload["code"], "draft_invalid", (bad, payload))
            self.assertEqual(self.daemon.connections, 0)

    def test_matched_fields_valid_variants_ok(self):
        self.daemon.set_handler(ok_handler(to=DM_JID))
        for good in (["jid"], ["phone"], ["alias"], ["system_name", "push_name"]):
            rec = self.make_draft_record()
            rec["matched_fields"] = good
            rec["record_sha256"] = _record_sha(rec)
            self.write_record("draft-" + rec["draft_id"] + ".json", rec)
            payload, is_err = self.call("send_message",
                                        {"draft_id": rec["draft_id"],
                                         "text_sha256": rec["text_sha256"]})
            self.assertFalse(is_err, (good, payload))
            self.assertEqual(payload["status"], "accepted", (good, payload))

    def test_group_left_after_prepare_rejected_at_send(self):
        p = self.prepare_ok(recipient=GROUP_JID)
        self.resolver.eligible[GROUP_JID] = RecipientError("left_group", "left_group")
        payload, is_err = self.call("send_message",
                                    {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        self.assertTrue(is_err, payload)
        self.assertEqual(payload["code"], "left_group")
        self.assertEqual(payload.get("draft_id"), p["draft_id"])
        self.assertEqual(self.daemon.connections, 0)
        self.assertNotIn("intent-" + p["draft_id"] + ".json", self.journal_files())

    def test_eligibility_store_unavailable_rejected(self):
        p = self.prepare_ok()
        self.resolver.eligible[DM_JID] = RecipientError("store_unavailable", "x")
        payload, is_err = self.call("send_message",
                                    {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        self.assertTrue(is_err)
        self.assertEqual(payload["code"], "store_unavailable")

    def test_symlink_or_0644_draft_rejected(self):
        # 0644 draft
        rec = self.make_draft_record()
        self.write_record("draft-" + rec["draft_id"] + ".json", rec, mode=0o644)
        payload, is_err = self.call("send_message",
                                    {"draft_id": rec["draft_id"], "text_sha256": rec["text_sha256"]})
        self.assertTrue(is_err, payload)
        self.assertEqual(self.daemon.connections, 0)
        # symlinked draft
        rec2 = self.make_draft_record()
        outside = self.root / "outside.json"
        outside.write_text(json.dumps(rec2, sort_keys=True))
        outside.chmod(0o600)
        target = self.journal_dir / ("draft-" + rec2["draft_id"] + ".json")
        os.symlink(str(outside), str(target))
        payload, is_err = self.call("send_message",
                                    {"draft_id": rec2["draft_id"], "text_sha256": rec2["text_sha256"]})
        self.assertTrue(is_err, payload)
        self.assertEqual(self.daemon.connections, 0)


# ================================================================= status
class StatusTests(TrustedCase):
    def test_status_not_found(self):
        did = secrets.token_hex(16)
        payload, is_err = self.call("message_status", {"draft_id": did})
        self.assertFalse(is_err, payload)
        self.assertEqual(payload, {"status": "not_found", "draft_id": did})

    def test_status_draft_and_expired(self):
        p = self.prepare_ok()
        payload, is_err = self.call("message_status", {"draft_id": p["draft_id"]})
        self.assertFalse(is_err)
        self.assertEqual(payload, {"status": "draft", "draft_id": p["draft_id"],
                                   "expires_at": int(NOW0) + 900})
        payload, _ = self.call("message_status", {"draft_id": p["draft_id"]},
                               now=NOW0 + 1000)
        self.assertEqual(payload, {"status": "expired", "draft_id": p["draft_id"]})

    def test_status_intent_only(self):
        rec = self.make_draft_record()
        self.write_record("draft-" + rec["draft_id"] + ".json", rec)
        self.write_record("intent-" + rec["draft_id"] + ".json",
                          {"draft_id": rec["draft_id"], "jid": rec["jid"],
                           "type": rec["type"], "text_sha256": rec["text_sha256"],
                           "created_at": rec["created_at"]})
        payload, is_err = self.call("message_status", {"draft_id": rec["draft_id"]})
        self.assertFalse(is_err)
        self.assertEqual(payload, {"status": "uncertain", "draft_id": rec["draft_id"]})

    def test_status_result_exact_keys_no_journal_warning(self):
        self.daemon.set_handler(ok_handler(to=DM_JID, store_warning="w"))
        p = self.prepare_ok()
        self.call("send_message", {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        payload, is_err = self.call("message_status", {"draft_id": p["draft_id"]})
        self.assertFalse(is_err)
        self.assertEqual(payload["status"], "accepted")
        self.assertEqual(payload["draft_id"], p["draft_id"])
        self.assertEqual(payload["message_id"], MESSAGE_ID_OK)
        self.assertEqual(payload["to"], DM_JID)
        self.assertEqual(payload["store_warning"], "w")
        self.assertNotIn("journal_warning", payload)
        self.assertNotIn("meaning", payload)
        self.assertEqual(set(payload), {"status", "draft_id", "message_id", "to",
                                        "store_warning"})

    def test_status_swept_never_sent_not_found(self):
        p = self.prepare_ok()
        os.unlink(self.journal_dir / ("draft-" + p["draft_id"] + ".json"))
        payload, _ = self.call("message_status", {"draft_id": p["draft_id"]})
        self.assertEqual(payload, {"status": "not_found", "draft_id": p["draft_id"]})

    def test_status_uncertain_result_keys(self):
        self.daemon.set_handler(err_handler("boom"))
        p = self.prepare_ok()
        self.call("send_message", {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        payload, _ = self.call("message_status", {"draft_id": p["draft_id"]})
        self.assertEqual(payload["status"], "uncertain")
        self.assertEqual(payload["code"], "daemon_error")
        self.assertEqual(payload["error"], "boom")
        self.assertEqual(set(payload), {"status", "draft_id", "code", "error"})


# ================================================================= §8.5 outcomes
class OutcomeTests(TrustedCase):
    def _send_prepared(self, handler=None, recipient=DM_JID, text="hello world"):
        if handler is not None:
            self.daemon.set_handler(handler)
        p = self.prepare_ok(recipient=recipient, text=text)
        payload, is_err = self.call("send_message",
                                    {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        return p, payload, is_err

    def test_queue_refused_exact_literals(self):
        for lit in ("request timed out in the send queue before dispatch; it was not sent",
                    "send spacing exceeded request timeout before dispatch; it was not sent"):
            p, payload, is_err = self._send_prepared(handler=err_handler(lit))
            self.assertFalse(is_err, payload)
            self.assertEqual(payload["status"], "not_sent", payload)
            self.assertEqual(payload["code"], "queue_refused", payload)
            self.assertEqual(set(payload), {"status", "draft_id", "code"})

    def test_startswith_literals_pinned_codes(self):
        cases = [
            ("--to is required", "to_required"),
            ("--to is required: really", "to_required"),
            ("unsupported send delegate version", "unsupported_delegate_version"),
            ("unsupported send delegate version: 2", "unsupported_delegate_version"),
            ("read last send marker: boom", "last_send_marker_read"),
            ("write last send marker: boom", "last_send_marker_write"),
            ("send text to the linked account itself is not supported", "self_recipient"),
            ("send text to the linked account itself is not supported-ish", "self_recipient"),
        ]
        for err, code in cases:
            p, payload, _ = self._send_prepared(handler=err_handler(err))
            self.assertEqual(payload["status"], "not_sent", (err, payload))
            self.assertEqual(payload["code"], code, (err, payload))

    def test_uncertain_markers_beat_startswith(self):
        for err in ("failed after dispatch and may still have gone through: read last send marker: x",
                    "send failed after dispatch",
                    "oops may still have gone through",
                    "wrapped: --to is required after dispatch"):
            p, payload, _ = self._send_prepared(handler=err_handler(err))
            self.assertEqual(payload["status"], "uncertain", (err, payload))
            self.assertEqual(payload["code"], "daemon_error", (err, payload))

    def test_wrapped_queue_text_is_uncertain(self):
        for err in ("wrapped error containing send spacing exceeded request timeout before dispatch; it was not sent",
                    "x send spacing exceeded",
                    "send spacing exceeded"):  # bare containing, not exact
            p, payload, _ = self._send_prepared(handler=err_handler(err))
            self.assertEqual(payload["status"], "uncertain", (err, payload))

    def test_other_daemon_error_uncertain_truncated(self):
        long_err = "word " * 200
        p, payload, _ = self._send_prepared(handler=err_handler(long_err))
        self.assertEqual(payload["status"], "uncertain")
        self.assertEqual(payload["code"], "daemon_error")
        self.assertEqual(payload["error"], "word " * 40)
        self.assertEqual(set(payload), {"status", "draft_id", "code", "error"})
        # status rebuild same (no journal_warning)
        sp, _ = self.call("message_status", {"draft_id": p["draft_id"]})
        self.assertEqual(sp, payload)
        # duplicate rebuild same key set
        dp, _ = self.call("send_message", {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        self.assertEqual(dp, payload)

    def test_request_deadline_passed_stays_uncertain(self):
        p, payload, _ = self._send_prepared(
            handler=err_handler("request deadline passed before dispatch; it was not sent"))
        self.assertEqual(payload["status"], "uncertain")
        self.assertEqual(payload["code"], "daemon_error")

    def test_invalid_in_post_dispatch_error_uncertain(self):
        p, payload, _ = self._send_prepared(handler=err_handler("invalid recipient after dispatch"))
        self.assertEqual(payload["status"], "uncertain")

    def test_accepted_dm_rewrites(self):
        for to in ("987654321@lid", "987654321@c.us", "987654321@hosted",
                   "987654321@hosted.lid", "987654321@s.whatsapp.net"):
            p, payload, _ = self._send_prepared(handler=ok_handler(to=to))
            self.assertEqual(payload["status"], "accepted", (to, payload))
            self.assertEqual(payload["to"], to)
            self.assertEqual(payload["recipient_rewritten"], True, (to, payload))

    def test_accepted_dm_same_to_no_rewritten_key(self):
        p, payload, _ = self._send_prepared(handler=ok_handler(to=DM_JID))
        self.assertEqual(payload["status"], "accepted")
        self.assertNotIn("recipient_rewritten", payload)

    def test_accepted_group_requires_exact_to(self):
        p, payload, _ = self._send_prepared(handler=ok_handler(to=GROUP_JID),
                                            recipient=GROUP_JID)
        self.assertEqual(payload["status"], "accepted", payload)
        self.assertNotIn("recipient_rewritten", payload)

    def test_group_wrong_to_uncertain_receipt_unverified_with_id(self):
        p, payload, _ = self._send_prepared(handler=ok_handler(to="999@g.us"),
                                            recipient=GROUP_JID)
        self.assertEqual(payload["status"], "uncertain", payload)
        self.assertEqual(payload["code"], "receipt_unverified", payload)
        self.assertEqual(payload.get("message_id"), MESSAGE_ID_OK)
        self.assertEqual(payload.get("to"), "999@g.us")

    def test_receipt_unverified_astral_to_truncated_to_128_bytes(self):
        long_to = "\U0001F600" * 200
        self.assertEqual(len(long_to.encode("utf-8")), 800)
        def h(conn, req):
            return {"ok": True, "sent": True, "id": MESSAGE_ID_OK, "to": long_to}
        p, payload, _ = self._send_prepared(handler=h)
        self.assertEqual(payload["status"], "uncertain", payload)
        self.assertEqual(payload["code"], "receipt_unverified", payload)
        self.assertLessEqual(len(payload["to"].encode("utf-8")), 128, payload)
        want = {"status", "draft_id", "code", "message_id", "to"}
        self.assertEqual(set(payload), want, payload)
        dp, _ = self.call("send_message", {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        self.assertEqual(dp, payload, dp)
        self.assertLessEqual(len(dp["to"].encode("utf-8")), 128, dp)
        sp, _ = self.call("message_status", {"draft_id": p["draft_id"]})
        self.assertEqual(sp, payload, sp)
        self.assertLessEqual(len(sp["to"].encode("utf-8")), 128, sp)

    def test_dm_rewrite_to_group_or_newsletter_uncertain_with_id(self):
        for to in ("123@g.us", "123@newsletter"):
            p, payload, _ = self._send_prepared(handler=ok_handler(to=to))
            self.assertEqual(payload["status"], "uncertain", (to, payload))
            self.assertEqual(payload["code"], "receipt_unverified", (to, payload))
            self.assertEqual(payload.get("message_id"), MESSAGE_ID_OK, (to, payload))

    def test_malformed_ok_variants_uncertain(self):
        variants = [
            {"ok": True, "sent": False, "id": MESSAGE_ID_OK, "to": DM_JID},
            {"ok": True, "sent": True, "id": "bad id!", "to": DM_JID},
            {"ok": True, "sent": True, "id": "short", "to": DM_JID},
            {"ok": True, "sent": True, "to": DM_JID},                    # no id
            {"ok": True, "sent": True, "id": MESSAGE_ID_OK},             # no to
            {"ok": True, "sent": True, "id": MESSAGE_ID_OK, "to": ""},
            {"ok": True, "sent": True, "id": 5, "to": DM_JID},
            {"ok": True, "sent": True, "id": MESSAGE_ID_OK, "to": 5},
            {"ok": True, "sent": True, "id": MESSAGE_ID_OK, "to": "noatsign"},
            {"ok": True, "sent": True, "id": MESSAGE_ID_OK, "to": "a@b@c"},
            {"ok": True, "sent": True, "id": MESSAGE_ID_OK, "to": "@lid"},
            {"ok": True, "sent": True, "id": MESSAGE_ID_OK, "to": "a.b@lid"},
            {"ok": True, "sent": True, "id": MESSAGE_ID_OK, "to": "a:1@s.whatsapp.net"},
        ]
        for v in variants:
            def h(conn, req, v=v):
                return v
            p, payload, _ = self._send_prepared(handler=h)
            self.assertEqual(payload["status"], "uncertain", (v, payload))
            self.assertEqual(payload["code"], "receipt_unverified", (v, payload))

    def test_message_id_only_ok_reply_receipt_unverified_no_message_id(self):
        # Finding 1 / SS1 F-2 + SS8.5: daemon reply field is `id` only.
        # A reply with only `message_id` (no `id`) must never be accepted.
        def h(conn, req):
            return {"ok": True, "sent": True,
                    "message_id": MESSAGE_ID_OK, "to": DM_JID}
        p, payload, _ = self._send_prepared(handler=h)
        self.assertEqual(payload["status"], "uncertain", payload)
        self.assertEqual(payload["code"], "receipt_unverified", payload)
        self.assertNotIn("message_id", payload, payload)
        self.assertEqual(payload.get("to"), DM_JID, payload)
        # Duplicate / status rebuilds agree (no bogus id persisted).
        dp, _ = self.call("send_message", {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        self.assertEqual(dp, payload, dp)
        sp, _ = self.call("message_status", {"draft_id": p["draft_id"]})
        self.assertEqual(sp, payload, sp)

    def test_bad_id_with_good_message_id_receipt_unverified(self):
        def h(conn, req):
            return {"ok": True, "sent": True, "id": "bad id!",
                    "message_id": MESSAGE_ID_OK, "to": DM_JID}
        p, payload, _ = self._send_prepared(handler=h)
        self.assertEqual(payload["status"], "uncertain", payload)
        self.assertEqual(payload["code"], "receipt_unverified", payload)
        self.assertNotIn("message_id", payload, payload)

    def test_good_id_with_junk_message_id_accepted(self):
        def h(conn, req):
            return {"ok": True, "sent": True, "id": MESSAGE_ID_OK,
                    "message_id": "junk!", "to": DM_JID}
        p, payload, _ = self._send_prepared(handler=h)
        self.assertEqual(payload["status"], "accepted", payload)
        self.assertEqual(payload.get("message_id"), MESSAGE_ID_OK, payload)

    def test_ok_not_true_without_error_daemon_error(self):
        def h(conn, req):
            return {"ok": 1, "sent": True, "id": MESSAGE_ID_OK, "to": DM_JID}
        p, payload, _ = self._send_prepared(handler=h)
        self.assertEqual(payload["status"], "uncertain", payload)
        self.assertEqual(payload["code"], "daemon_error", payload)

    def test_malformed_json_reply_uncertain(self):
        def h(conn, req):
            return b"this is not json{{{"
        p, payload, _ = self._send_prepared(handler=h)
        self.assertEqual(payload["status"], "uncertain", payload)
        self.assertEqual(payload["code"], "internal_error", payload)

    def test_empty_reply_uncertain(self):
        def h(conn, req):
            return b""
        p, payload, _ = self._send_prepared(handler=h)
        self.assertEqual(payload["status"], "uncertain", payload)
        self.assertEqual(payload["code"], "internal_error", payload)

    def test_reply_not_a_dict_uncertain(self):
        def h(conn, req):
            return b"[1,2,3]"
        p, payload, _ = self._send_prepared(handler=h)
        self.assertEqual(payload["status"], "uncertain", payload)
        self.assertEqual(payload["code"], "internal_error", payload)

    def test_error_reply_without_error_text(self):
        def h(conn, req):
            return {"ok": False}
        p, payload, _ = self._send_prepared(handler=h)
        self.assertEqual(payload["status"], "uncertain", payload)
        self.assertEqual(payload["code"], "daemon_error", payload)

    def test_timeout_uncertain(self):
        def h(conn, req):
            time.sleep(2)
            return {"ok": True, "sent": True, "id": MESSAGE_ID_OK, "to": DM_JID}
        # shorten via monkeypatch of constant if present else rely on handler delay < timeout?
        # We patch the module timeout constant to 0.3s for this test.
        old = getattr(wand_trusted_send, "READ_TIMEOUT", None)
        wand_trusted_send.READ_TIMEOUT = 0.3
        self.addCleanup(lambda: setattr(wand_trusted_send, "READ_TIMEOUT", old))
        try:
            p, payload, _ = self._send_prepared(handler=h)
        finally:
            wand_trusted_send.READ_TIMEOUT = old
        self.assertEqual(payload["status"], "uncertain", payload)
        self.assertEqual(payload["code"], "internal_error", payload)
        self.assertEqual(payload["draft_id"], p["draft_id"])

    def test_sendall_error_uncertain(self):
        # handler closes conn abruptly without reply after reading partial?
        def h(conn, req):
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                            (1).to_bytes(4, "little") + (0).to_bytes(4, "little")) if False else None
            conn.close()
            return None
        p, payload, _ = self._send_prepared(handler=h)
        self.assertEqual(payload["status"], "uncertain", payload)
        self.assertEqual(payload["code"], "internal_error", payload)

    def test_store_warning_truncated_and_astral(self):
        warn = "😀" * 300
        def h(conn, req):
            return {"ok": True, "sent": True, "id": MESSAGE_ID_OK, "to": DM_JID,
                    "store_warning": warn}
        p, payload, _ = self._send_prepared(handler=h)
        self.assertEqual(payload["status"], "accepted", payload)
        self.assertEqual(payload["store_warning"], "😀" * 200)
        self.assertEqual(len(payload["store_warning"]), 200)
        # status round-trips
        sp, _ = self.call("message_status", {"draft_id": p["draft_id"]})
        self.assertEqual(sp["store_warning"], "😀" * 200)
        # record carries truncated value
        rec = self.read_record("result-" + p["draft_id"] + ".json")
        self.assertEqual(rec["store_warning"], "😀" * 200)

    def test_store_warning_nonstring_dropped(self):
        def h(conn, req):
            return {"ok": True, "sent": True, "id": MESSAGE_ID_OK, "to": DM_JID,
                    "store_warning": 123}
        p, payload, _ = self._send_prepared(handler=h)
        self.assertEqual(payload["status"], "accepted", payload)
        self.assertNotIn("store_warning", payload)

    def test_oversize_store_warning_dropped_from_record_only(self):
        # Craft reply whose record would exceed 4096 if store_warning kept,
        # but reply still carries (truncated) store_warning.
        # Truncation to 200 cp means oversize needs another big field: use a long
        # `to`? No -- DM to capped 128 bytes for accepted. Use long error on
        # uncertain path instead is covered elsewhere; here use `to` long on
        # receipt_unverified path (to truncated 128).
        # Direct approach: accepted with huge store_warning value that is
        # non-truncatable? Spec truncates to 200 first, so record fits.
        # Instead verify §7.3 mechanism via a huge `error` on uncertain:
        # error truncated to 200 too. So oversize can only arise if truncation
        # still leaves >4096 -- not possible with 200cp. Test instead that a
        # reply with store_warning near cap still records and replies.
        warn = "w" * 200
        def h(conn, req):
            return {"ok": True, "sent": True, "id": MESSAGE_ID_OK, "to": DM_JID,
                    "store_warning": warn}
        p, payload, _ = self._send_prepared(handler=h)
        self.assertEqual(payload["store_warning"], warn)
        rec = self.read_record("result-" + p["draft_id"] + ".json")
        self.assertEqual(rec["store_warning"], warn)
        raw = (self.journal_dir / ("result-" + p["draft_id"] + ".json")).read_bytes()
        self.assertLessEqual(len(raw), 4096)

    def test_connect_refused_not_sent_then_cached_then_new_draft(self):
        # point store at a dead socket path: remove fake sock, bind nothing
        sock_path = self.store / ".send.sock"
        # daemon still listening on renamed path? We moved it; close listener
        # by shutting daemon, then no listener at path (file may remain stale)
        self.daemon.close()
        try:
            os.unlink(str(sock_path))
        except OSError:
            pass
        # now connect -> ENOENT/refused
        p = self.prepare_ok()
        payload, is_err = self.call("send_message",
                                    {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        self.assertFalse(is_err, payload)
        self.assertEqual(payload["status"], "not_sent", payload)
        self.assertIn(payload["code"], ("connect_refused", "socket_unavailable"), payload)
        self.assertEqual(set(payload), {"status", "draft_id", "code"})
        # restart a daemon at same path and verify cached not_sent, no connect
        self.daemon2 = FakeDaemon(self.tmp).start()
        self.addCleanup(lambda: self.daemon2.close())
        os.rename(self.daemon2.path, str(sock_path))
        self.daemon2.path = str(sock_path)
        self.daemon2.set_handler(ok_handler(to=DM_JID))
        payload2, _ = self.call("send_message",
                                {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        self.assertEqual(payload2["status"], "not_sent", payload2)
        self.assertEqual(self.daemon2.connections, 0)
        # new draft -> accepted, distinct ids
        p2 = self.prepare_ok()
        self.assertNotEqual(p2["draft_id"], p["draft_id"])
        payload3, _ = self.call("send_message",
                                {"draft_id": p2["draft_id"], "text_sha256": p2["text_sha256"]})
        self.assertEqual(payload3["status"], "accepted", payload3)
        self.assertEqual(self.daemon2.connections, 1)

    def test_socket_stat_failure_not_sent(self):
        # replace socket with regular file -> stat check fails -> not_sent socket_unavailable
        sock_path = self.store / ".send.sock"
        # remove listener file (daemon thread still holds bound fd; unlink path)
        os.unlink(str(sock_path))
        sock_path.write_text("not a socket")
        sock_path.chmod(0o600)
        p = self.prepare_ok()
        payload, _ = self.call("send_message",
                               {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        self.assertEqual(payload["status"], "not_sent", payload)
        self.assertEqual(payload["code"], "socket_unavailable", payload)
        self.assertEqual(self.daemon.connections, 0)

    def test_fresh_dup_status_keysets_each_branch(self):
        cases = [
            (err_handler("request timed out in the send queue before dispatch; it was not sent"),
             "not_sent", "queue_refused", {"status", "draft_id", "code"}),
            (err_handler("--to is required"), "not_sent", "to_required",
             {"status", "draft_id", "code"}),
            (err_handler("some other daemon failure"), "uncertain", "daemon_error",
             {"status", "draft_id", "code", "error"}),
            (ok_handler(to="123@g.us"), "uncertain", "receipt_unverified",
             {"status", "draft_id", "code", "message_id", "to"}),
        ]
        for handler, status, code, want in cases:
            p, payload, _ = self._send_prepared(handler=handler)
            self.assertEqual(payload["status"], status, payload)
            self.assertEqual(payload["code"], code, payload)
            if want is not None:
                self.assertEqual(set(payload), want, payload)
            if code == "receipt_unverified":
                # Finding 3 / ss8.5: this branch is exactly
                # {status,draft_id,code,message_id?,to?} -- no error key.
                self.assertEqual(payload["message_id"], MESSAGE_ID_OK, payload)
                self.assertEqual(payload["to"], "123@g.us", payload)
                self.assertNotIn("error", payload)
            dp, _ = self.call("send_message", {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
            self.assertEqual(dp, payload, (payload, dp))
            sp, _ = self.call("message_status", {"draft_id": p["draft_id"]})
            self.assertEqual(sp, payload, (payload, sp))
        # connect_refused: no listener left to connect to still yields not_sent dup/status
        sock_path = self.store / ".send.sock"
        try:
            os.unlink(str(sock_path))
        except OSError:
            pass
        p = self.prepare_ok()
        payload, _ = self.call("send_message", {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        self.assertEqual(payload["status"], "not_sent", payload)
        self.assertIn(payload["code"], ("connect_refused", "socket_unavailable"), payload)
        self.assertEqual(set(payload), {"status", "draft_id", "code"}, payload)
        dp, _ = self.call("send_message", {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        self.assertEqual(dp, payload, dp)
        sp, _ = self.call("message_status", {"draft_id": p["draft_id"]})
        self.assertEqual(sp, payload, sp)

    def test_not_sent_stored_error_never_reemitted(self):
        # Hand-crafted F1/F3 record: outcome not_sent carrying error must
        # rebuild with exactly fresh queue_refused shape (no error key).
        for outcome_code, extra in (("queue_refused", {}),
                                    ("connect_refused",
                                     {"message_id": MESSAGE_ID_OK, "to": DM_JID})):
            rec = self.make_draft_record()
            did = rec["draft_id"]
            self.write_record("draft-" + did + ".json", rec)
            self.write_record("intent-" + did + ".json",
                              {"draft_id": did, "jid": rec["jid"], "type": rec["type"],
                               "text_sha256": rec["text_sha256"], "created_at": rec["created_at"]})
            result = {"draft_id": did, "jid": rec["jid"], "type": rec["type"],
                      "text_sha256": rec["text_sha256"], "created_at": rec["created_at"],
                      "outcome": "not_sent", "code": outcome_code,
                      "error": "must not leak"}
            result.update(extra)
            self.write_record("result-" + did + ".json", result)
            for payload, _ in (self.call("message_status", {"draft_id": did}),
                               self.call("send_message", {"draft_id": did, "text_sha256": rec["text_sha256"]})):
                self.assertEqual(set(payload), {"status", "draft_id", "code"}, payload)
                self.assertEqual(payload["status"], "not_sent", payload)
                self.assertEqual(payload["code"], outcome_code, payload)
        self.assertEqual(self.daemon.connections, 0)

    def test_store_warning_only_on_accepted_fresh_dup_status(self):
        # Finding 2 / ss8.5: store_warning is pinned only on the accepted
        # reply. A daemon that includes it on error/not_sent/receipt
        # replies must not leak it into fresh, duplicate or status
        # shapes, nor into the stored result record.
        def err_sw(error):
            def h(conn, req):
                return {"ok": False, "error": error, "store_warning": "w"}
            return h

        def ok_sw(to):
            def h(conn, req):
                return {"ok": True, "sent": True, "id": MESSAGE_ID_OK,
                        "to": to, "store_warning": "w"}
            return h

        cases = [
            (err_sw("request timed out in the send queue before dispatch; it was not sent"),
             "not_sent", "queue_refused", {"status", "draft_id", "code"}),
            (err_sw("--to is required"), "not_sent", "to_required",
             {"status", "draft_id", "code"}),
            (err_sw("some other daemon failure"), "uncertain", "daemon_error",
             {"status", "draft_id", "code", "error"}),
            (err_sw("failed after dispatch; may still have gone through"),
             "uncertain", "daemon_error",
             {"status", "draft_id", "code", "error"}),
            (ok_sw("123@g.us"), "uncertain", "receipt_unverified",
             {"status", "draft_id", "code", "message_id", "to"}),
        ]
        for handler, status, code, want in cases:
            p, payload, is_err = self._send_prepared(handler=handler)
            self.assertFalse(is_err, payload)
            self.assertEqual(payload["status"], status, payload)
            self.assertEqual(payload["code"], code, payload)
            self.assertEqual(set(payload), want, payload)
            self.assertNotIn("store_warning", payload)
            rec = self.read_record("result-" + p["draft_id"] + ".json")
            self.assertNotIn("store_warning", rec)
            dp, _ = self.call("send_message",
                              {"draft_id": p["draft_id"],
                               "text_sha256": p["text_sha256"]})
            self.assertEqual(dp, payload, dp)
            sp, _ = self.call("message_status", {"draft_id": p["draft_id"]})
            self.assertEqual(sp, payload, sp)
        # Positive control: accepted still carries store_warning.
        p, payload, _ = self._send_prepared(handler=ok_sw(DM_JID))
        self.assertEqual(payload["status"], "accepted", payload)
        self.assertEqual(payload["store_warning"], "w", payload)
        self.assertEqual(set(payload),
                         {"status", "draft_id", "message_id", "to",
                          "meaning", "store_warning"}, payload)
        dp, _ = self.call("send_message",
                          {"draft_id": p["draft_id"],
                           "text_sha256": p["text_sha256"]})
        self.assertEqual(dp, payload, dp)
        sp, _ = self.call("message_status", {"draft_id": p["draft_id"]})
        self.assertEqual(sp["store_warning"], "w", sp)
        self.assertEqual(set(sp), {"status", "draft_id", "message_id", "to",
                                   "store_warning"}, sp)

    def test_stored_store_warning_not_reemitted_for_nonaccepted(self):
        # Rebuild side of Finding 2: a stored record carrying
        # store_warning for a non-accepted outcome must rebuild exactly
        # like the fresh ss8.5 shape for that branch (no store_warning).
        cases = [
            ("not_sent", "queue_refused", {},
             {"status", "draft_id", "code"}),
            ("uncertain", "daemon_error", {"error": "boom"},
             {"status", "draft_id", "code", "error"}),
            ("uncertain", "internal_error", {},
             {"status", "draft_id", "code"}),
            ("uncertain", "receipt_unverified",
             {"message_id": MESSAGE_ID_OK, "to": "123@g.us",
              "error": "must not leak"},
             {"status", "draft_id", "code", "message_id", "to"}),
        ]
        for outcome, code, extra, want in cases:
            rec = self.make_draft_record()
            did = rec["draft_id"]
            self.write_record("draft-" + did + ".json", rec)
            self.write_record("intent-" + did + ".json",
                              {"draft_id": did, "jid": rec["jid"],
                               "type": rec["type"],
                               "text_sha256": rec["text_sha256"],
                               "created_at": rec["created_at"]})
            result = {"draft_id": did, "jid": rec["jid"], "type": rec["type"],
                      "text_sha256": rec["text_sha256"],
                      "created_at": rec["created_at"], "outcome": outcome,
                      "code": code, "store_warning": "leak"}
            result.update(extra)
            self.write_record("result-" + did + ".json", result)
            for payload, _ in (
                    self.call("message_status", {"draft_id": did}),
                    self.call("send_message",
                              {"draft_id": did,
                               "text_sha256": rec["text_sha256"]})):
                self.assertEqual(set(payload), want, payload)
                self.assertEqual(payload["status"], outcome, payload)
                self.assertEqual(payload["code"], code, payload)
                self.assertNotIn("store_warning", payload)
        self.assertEqual(self.daemon.connections, 0)

    def test_injected_exception_after_connect_uncertain_with_draft_id(self):
        # Simulate by handler that raises in client? Instead: handler closes
        # with RST-like behaviour; plus direct unit: patch socket sendall to raise.
        # Simpler: daemon handler delays then client timeout already covered.
        # Here patch wand_trusted_send's socket creation via a handler that
        # accepts then immediately closes without reading -> sendall/recv may race.
        def h(conn, req):
            conn.close()
            return None
        p, payload, _ = self._send_prepared(handler=h)
        self.assertEqual(payload["status"], "uncertain", payload)
        self.assertEqual(payload["code"], "internal_error", payload)
        self.assertEqual(payload["draft_id"], p["draft_id"])
        self.assertNotEqual(payload.get("error"), "Stored snapshot unavailable.")

    def test_dispatch_exception_internal_error_fresh_dup_status(self):
        self.daemon.set_handler(ok_handler(to=DM_JID))
        p = self.prepare_ok()
        orig = wand_trusted_send._dispatch
        def boom(settings, rec, now_s):
            raise RuntimeError("local fault after intent")
        wand_trusted_send._dispatch = boom
        self.addCleanup(lambda: setattr(wand_trusted_send, "_dispatch", orig))
        try:
            payload, is_err = self.call("send_message", {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        finally:
            wand_trusted_send._dispatch = orig
        self.assertFalse(is_err, payload)
        self.assertEqual(payload["status"], "uncertain", payload)
        self.assertEqual(payload["code"], "internal_error", payload)
        self.assertEqual(set(payload), {"status", "draft_id", "code"}, payload)
        self.assertEqual(self.read_record("result-" + p["draft_id"] + ".json")["code"], "internal_error")
        dp, _ = self.call("send_message", {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        self.assertEqual(dp, payload, dp)
        sp, _ = self.call("message_status", {"draft_id": p["draft_id"]})
        self.assertEqual(sp, payload, sp)
        self.assertEqual(self.daemon.connections, 0)

    def test_bad_dispatch_outcome_internal_error_fresh_dup_status(self):
        # _dispatch returning a malformed outcome must not escape via the
        # outer guard without a code/result record (Finding 1).
        self.daemon.set_handler(ok_handler(to=DM_JID))
        p = self.prepare_ok()
        orig = wand_trusted_send._dispatch
        wand_trusted_send._dispatch = lambda settings, rec, now_s: {}
        self.addCleanup(lambda: setattr(wand_trusted_send, "_dispatch", orig))
        try:
            payload, is_err = self.call("send_message", {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        finally:
            wand_trusted_send._dispatch = orig
        self.assertFalse(is_err, payload)
        self.assertEqual(payload["status"], "uncertain", payload)
        self.assertEqual(payload["code"], "internal_error", payload)
        self.assertEqual(set(payload), {"status", "draft_id", "code"}, payload)
        rec = self.read_record("result-" + p["draft_id"] + ".json")
        self.assertEqual(rec["outcome"], "uncertain", rec)
        self.assertEqual(rec["code"], "internal_error", rec)
        dp, _ = self.call("send_message", {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        self.assertEqual(dp, payload, dp)
        sp, _ = self.call("message_status", {"draft_id": p["draft_id"]})
        self.assertEqual(sp, payload, sp)

    def test_socket_ctor_exception_internal_error_fresh_dup_status(self):
        self.daemon.set_handler(ok_handler(to=DM_JID))
        p = self.prepare_ok()
        orig_socket = wand_trusted_send._socket
        class BoomSocket:
            AF_UNIX = orig_socket.AF_UNIX
            SOCK_STREAM = orig_socket.SOCK_STREAM
            def socket(self, *a, **k):
                raise RuntimeError("socket() raising after intent")
        wand_trusted_send._socket = BoomSocket()
        self.addCleanup(lambda: setattr(wand_trusted_send, "_socket", orig_socket))
        try:
            payload, is_err = self.call("send_message", {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        finally:
            wand_trusted_send._socket = orig_socket
        self.assertFalse(is_err, payload)
        self.assertEqual(payload["status"], "uncertain", payload)
        self.assertEqual(payload["code"], "internal_error", payload)
        self.assertEqual(set(payload), {"status", "draft_id", "code"}, payload)
        dp, _ = self.call("send_message", {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        self.assertEqual(dp, payload, dp)
        sp, _ = self.call("message_status", {"draft_id": p["draft_id"]})
        self.assertEqual(sp, payload, sp)


    def test_intent_create_oserror_preintent_rejected_not_uncertain(self):
        # Finding 1 / ss8.2+ss8.3+ss4: Journal.create(intent) raising a
        # non-EEXIST OSError happens before any intent exists and before
        # any connect, so it is a pre-intent rejection (is_error=true),
        # never the post-intent uncertain/internal_error shape. The
        # draft stays usable and a corrected retry succeeds.
        import guarded_journal
        orig_create = guarded_journal.Journal.create

        def flaky(journal_self, name, record):
            if name.startswith("intent-"):
                raise OSError("intent create failed (simulated)")
            return orig_create(journal_self, name, record)

        guarded_journal.Journal.create = flaky
        self.addCleanup(
            lambda: setattr(guarded_journal.Journal, "create", orig_create))
        self.daemon.set_handler(ok_handler(to=DM_JID))
        p = self.prepare_ok()
        payload, is_err = self.call(
            "send_message",
            {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        guarded_journal.Journal.create = orig_create
        self.assertTrue(is_err, payload)
        self.assertEqual(payload,
                         {"status": "rejected", "code": "store_unavailable",
                          "reason": "store_unavailable",
                          "draft_id": p["draft_id"]})
        self.assertEqual(self.daemon.connections, 0)
        self.assertEqual(self.journal_files(),
                         ["draft-" + p["draft_id"] + ".json"])
        sp, _ = self.call("message_status", {"draft_id": p["draft_id"]})
        self.assertEqual(sp, {"status": "draft", "draft_id": p["draft_id"],
                              "expires_at": int(NOW0) + 900})
        payload2, is_err2 = self.call(
            "send_message",
            {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        self.assertFalse(is_err2, payload2)
        self.assertEqual(payload2["status"], "accepted", payload2)
        self.assertEqual(self.daemon.connections, 1)

    def test_lookup_exception_preintent_rejected_not_uncertain(self):
        # Finding 1 (generic pre-intent arm): an exception from the ss8.1
        # lookup, before any intent exists, is likewise a ss8.2
        # rejection, not uncertain/internal_error.
        self.daemon.set_handler(ok_handler(to=DM_JID))
        p = self.prepare_ok()
        orig_lookup = wand_trusted_send._lookup

        def boom(journal, draft_id):
            raise RuntimeError("lookup failed (simulated)")

        wand_trusted_send._lookup = boom
        self.addCleanup(
            lambda: setattr(wand_trusted_send, "_lookup", orig_lookup))
        try:
            payload, is_err = self.call(
                "send_message",
                {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        finally:
            wand_trusted_send._lookup = orig_lookup
        self.assertTrue(is_err, payload)
        self.assertEqual(payload,
                         {"status": "rejected", "code": "store_unavailable",
                          "reason": "store_unavailable",
                          "draft_id": p["draft_id"]})
        self.assertEqual(self.daemon.connections, 0)
        self.assertEqual(self.journal_files(),
                         ["draft-" + p["draft_id"] + ".json"])
        sp, _ = self.call("message_status", {"draft_id": p["draft_id"]})
        self.assertEqual(sp, {"status": "draft", "draft_id": p["draft_id"],
                              "expires_at": int(NOW0) + 900})
        payload2, is_err2 = self.call(
            "send_message",
            {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        self.assertFalse(is_err2, payload2)
        self.assertEqual(payload2["status"], "accepted", payload2)
        self.assertEqual(self.daemon.connections, 1)


# ================================================================= skip mode / T4
class SkipModeTests(TrustedCase):
    def test_skip_off_rejects_recipient_text_form(self):
        payload, is_err = self.call("send_message",
                                    {"recipient": DM_JID, "text": "hi"},
                                    settings=self.settings(skip=False))
        self.assertTrue(is_err, payload)
        self.assertEqual(payload["code"], "skip_draft_disabled")
        self.assertEqual(set(payload), {"status", "code", "reason"})
        self.assertEqual(self.daemon.connections, 0)
        self.assertEqual(self.journal_files(), [])

    def test_skip_on_accepted_always_draft_id(self):
        self.daemon.set_handler(ok_handler(to=DM_JID))
        payload, is_err = self.call("send_message",
                                    {"recipient": DM_JID, "text": "hello world"},
                                    settings=self.settings(skip=True))
        self.assertFalse(is_err, payload)
        self.assertEqual(payload["status"], "accepted")
        self.assertIn("draft_id", payload)
        self.assertRegex(payload["draft_id"], r"^[a-f0-9]{32}$")
        self.assertEqual(self.daemon.connections, 1)
        # draft+intent+result all present
        self.assertIn("draft-" + payload["draft_id"] + ".json", self.journal_files())

    def test_skip_on_invalid_text_no_intent(self):
        payload, is_err = self.call("send_message",
                                    {"recipient": DM_JID, "text": ""},
                                    settings=self.settings(skip=True))
        self.assertTrue(is_err)
        self.assertEqual(payload["code"], "invalid_text")
        self.assertEqual(self.journal_files(), [])

    def test_skip_on_ambiguous_rejected_no_intent(self):
        self.resolver.resolve_map["Sam"] = RecipientError(
            "recipient_ambiguous", "ambiguous",
            [{"name": "A", "type": "dm", "jid": DM_JID}])
        payload, is_err = self.call("send_message",
                                    {"recipient": "Sam", "text": "hi"},
                                    settings=self.settings(skip=True))
        self.assertTrue(is_err)
        self.assertEqual(payload["code"], "recipient_ambiguous")
        self.assertEqual(payload["candidates"][0]["jid"], DM_JID)
        self.assertEqual(self.journal_files(), [])
        self.assertEqual(self.daemon.connections, 0)



    # --- exL (E1): rejection reason names the accepted forms; a lone
    # draft_id (the observed E1 model call) must be one deterministic
    # correction away, still pre-intent with no daemon connect. ---
    def test_send_invalid_arguments_reason_names_accepted_forms_skip_on(self):
        p0 = self.prepare_ok()
        variants = (
            {"draft_id": p0["draft_id"]},
            {"draft_id": p0["draft_id"], "text_sha256": p0["text_sha256"],
             "extra": 1},
            {},
            {"recipient": DM_JID},
            {"recipient": DM_JID, "text": "hi", "draft_id": p0["draft_id"]},
            {"recipient": 5, "text": "hi"},
        )
        for args in variants:
            payload, is_err = self.call("send_message", args,
                                        settings=self.settings(skip=True))
            self.assertTrue(is_err, (args, payload))
            self.assertEqual(payload["code"], "invalid_arguments",
                             (args, payload))
            self.assertIn("draft_id and text_sha256", payload["reason"],
                          (args, payload))
            self.assertIn("recipient and text", payload["reason"],
                          (args, payload))
        self.assertEqual(self.daemon.connections, 0)
        self.assertNotIn("intent-" + p0["draft_id"] + ".json",
                         self.journal_files())

    def test_send_invalid_arguments_reason_names_accepted_forms_skip_off(self):
        p0 = self.prepare_ok()
        variants = (
            {"draft_id": p0["draft_id"]},
            {},
            {"draft_id": p0["draft_id"], "text_sha256": 5},
        )
        for args in variants:
            payload, is_err = self.call("send_message", args,
                                        settings=self.settings(skip=False))
            self.assertTrue(is_err, (args, payload))
            self.assertEqual(payload["code"], "invalid_arguments",
                             (args, payload))
            self.assertIn("draft_id and text_sha256", payload["reason"],
                          (args, payload))
            self.assertNotIn("recipient and text", payload["reason"],
                             (args, payload))
        self.assertEqual(self.daemon.connections, 0)
        self.assertNotIn("intent-" + p0["draft_id"] + ".json",
                         self.journal_files())

    def test_skip_on_lone_draft_id_then_single_correction_succeeds(self):
        self.daemon.set_handler(ok_handler(to=DM_JID))
        p0 = self.prepare_ok()
        payload, is_err = self.call("send_message",
                                    {"draft_id": p0["draft_id"]},
                                    settings=self.settings(skip=True))
        self.assertTrue(is_err, payload)
        self.assertEqual(payload["code"], "invalid_arguments", payload)
        self.assertEqual(self.daemon.connections, 0)
        self.assertNotIn("intent-" + p0["draft_id"] + ".json",
                         self.journal_files())
        payload2, is_err2 = self.call(
            "send_message",
            {"draft_id": p0["draft_id"], "text_sha256": p0["text_sha256"]},
            settings=self.settings(skip=True))
        self.assertFalse(is_err2, payload2)
        self.assertEqual(payload2["status"], "accepted", payload2)
        self.assertEqual(self.daemon.connections, 1)

# ================================================================= sweep / concurrency / misc
class SweepTests(TrustedCase):
    def test_prepare_sweeps_expired_and_result_drafts(self):
        # expired draft
        old = self.make_draft_record(created=int(NOW0) - 5000)
        self.write_record("draft-" + old["draft_id"] + ".json", old)
        # draft with result
        done = self.make_draft_record(created=int(NOW0) - 10)
        self.write_record("draft-" + done["draft_id"] + ".json", done)
        self.write_record("result-" + done["draft_id"] + ".json",
                          {"draft_id": done["draft_id"], "jid": done["jid"],
                           "type": done["type"], "text_sha256": done["text_sha256"],
                           "created_at": done["created_at"], "outcome": "accepted",
                           "message_id": MESSAGE_ID_OK, "to": DM_JID})
        # intent only (no draft) must be kept; fresh draft kept
        intent = self.make_draft_record(created=int(NOW0) - 10)
        self.write_record("intent-" + intent["draft_id"] + ".json",
                          {"draft_id": intent["draft_id"], "jid": intent["jid"],
                           "type": intent["type"], "text_sha256": intent["text_sha256"],
                           "created_at": intent["created_at"]})
        payload, is_err = self.prepare(now=NOW0)
        self.assertFalse(is_err, payload)
        names = self.journal_files()
        self.assertNotIn("draft-" + old["draft_id"] + ".json", names)
        self.assertNotIn("draft-" + done["draft_id"] + ".json", names)
        self.assertIn("result-" + done["draft_id"] + ".json", names)
        self.assertIn("intent-" + intent["draft_id"] + ".json", names)
        self.assertIn("draft-" + payload["draft_id"] + ".json", names)

    def test_status_after_sweep_expired_never_sent_not_found(self):
        old = self.make_draft_record(created=int(NOW0) - 5000)
        self.write_record("draft-" + old["draft_id"] + ".json", old)
        self.prepare(now=NOW0)  # triggers sweep
        payload, _ = self.call("message_status", {"draft_id": old["draft_id"]}, now=NOW0)
        self.assertEqual(payload, {"status": "not_found", "draft_id": old["draft_id"]})

    def test_status_unreadable_or_oversize_draft_not_found(self):
        for mode, body in ((0o644, None), (0o600, "x" * 40000)):
            rec = self.make_draft_record()
            did = rec["draft_id"]
            if body is None:
                self.write_record("draft-" + did + ".json", rec, mode=mode)
            else:
                pth = self.journal_dir / ("draft-" + did + ".json")
                pth.write_text(body, encoding="utf-8"); pth.chmod(0o600)
            payload, is_err = self.call("message_status", {"draft_id": did})
            self.assertFalse(is_err, payload)
            self.assertEqual(payload, {"status": "not_found", "draft_id": did}, payload)
        # contrast: readable expired draft still returns expired
        rec = self.make_draft_record(created=int(NOW0) - 5000)
        self.write_record("draft-" + rec["draft_id"] + ".json", rec)
        payload, _ = self.call("message_status", {"draft_id": rec["draft_id"]}, now=NOW0)
        self.assertEqual(payload, {"status": "expired", "draft_id": rec["draft_id"]}, payload)


class ConcurrencyTests(TrustedCase):
    def test_concurrent_sends_one_connect(self):
        self.daemon.set_handler(ok_handler(to=DM_JID))
        p = self.prepare_ok()
        args = {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]}
        results = []

        def worker():
            results.append(self.call("send_message", args))

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertEqual(self.daemon.connections, 1)
        for payload, is_err in results:
            self.assertFalse(is_err, payload)
            self.assertIn(payload["status"], ("accepted", "uncertain"), payload)

    def test_eexist_loser_reruns_lookup_never_connects(self):
        # Pre-create intent, then send -> uncertain exact shape, no connect.
        # (The true race is covered by concurrent test; EEXIST path in code
        # re-runs lookup so a winner result written meanwhile is returned.)
        self.daemon.set_handler(ok_handler(to=DM_JID))
        p = self.prepare_ok()
        rec = self.read_record("draft-" + p["draft_id"] + ".json")
        self.write_record("intent-" + p["draft_id"] + ".json",
                          {"draft_id": p["draft_id"], "jid": rec["jid"],
                           "type": rec["type"], "text_sha256": rec["text_sha256"],
                           "created_at": rec["created_at"]})
        # winner result lands
        self.write_record("result-" + p["draft_id"] + ".json",
                          {"draft_id": p["draft_id"], "jid": rec["jid"],
                           "type": rec["type"], "text_sha256": rec["text_sha256"],
                           "created_at": rec["created_at"], "outcome": "accepted",
                           "message_id": MESSAGE_ID_OK, "to": DM_JID})
        payload, is_err = self.call("send_message",
                                    {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        self.assertFalse(is_err)
        self.assertEqual(payload["status"], "accepted")
        self.assertEqual(self.daemon.connections, 0)


class JournalFailureTests(TrustedCase):
    def test_result_write_failure_journal_warning(self):
        # After a successful send, make result create fail by pre-creating a
        # directory with the result name? O_EXCL create on a dir path fails.
        # Simpler: monkeypatch Journal.create to fail only for result-*.
        import guarded_journal
        orig = guarded_journal.Journal.create

        def flaky(self, name, record):
            if name.startswith("result-"):
                raise OSError("disk full (simulated)")
            return orig(self, name, record)

        guarded_journal.Journal.create = flaky
        self.addCleanup(lambda: setattr(guarded_journal.Journal, "create", orig))
        self.daemon.set_handler(ok_handler(to=DM_JID))
        p = self.prepare_ok()
        payload, is_err = self.call("send_message",
                                    {"draft_id": p["draft_id"], "text_sha256": p["text_sha256"]})
        self.assertFalse(is_err, payload)
        self.assertEqual(payload["status"], "accepted", payload)
        self.assertEqual(payload["message_id"], MESSAGE_ID_OK)
        self.assertEqual(payload["journal_warning"], True)

    def test_astral_4000_byte_text_roundtrip(self):
        # "😀" is 4 bytes UTF-8; 1000 of them = 4000 bytes exactly
        text = "😀" * 1000
        self.assertEqual(len(text.encode("utf-8")), 4000)
        self.daemon.set_handler(ok_handler(to=DM_JID))
        payload, is_err = self.call("prepare_message",
                                    {"recipient": DM_JID, "text": text})
        self.assertFalse(is_err, payload)
        payload2, is_err2 = self.call("send_message",
                                      {"draft_id": payload["draft_id"],
                                       "text_sha256": payload["text_sha256"]})
        self.assertFalse(is_err2, payload2)
        self.assertEqual(payload2["status"], "accepted")
        self.assertEqual(self.daemon.requests[0]["message"], text)
        sp, _ = self.call("message_status", {"draft_id": payload["draft_id"]})
        self.assertEqual(sp["status"], "accepted")


class DefaultResolverTests(TrustedCase):
    def test_default_resolver_is_real_module(self):
        # Without injection, prepare with JID must attempt real store (fake store
        # has no DB) -> store_unavailable rejection, proving default wiring.
        payload, is_err = wand_trusted_send.call(
            "prepare_message", {"recipient": DM_JID, "text": "hi"},
            self.settings(), now=NOW0)
        self.assertTrue(is_err, payload)
        self.assertEqual(payload["code"], "store_unavailable", payload)




class DeadlineWiringTests(TrustedCase):
    """Finding 1 (ss5.1/ss5.6): production prepare/send must pass a
    monotonic progress deadline ~5s ahead to the resolver, on both the
    prepare path (resolve) and the send-time eligibility re-run
    (check_eligible). The fake records the deadline it receives."""

    def _assert_future_deadline(self, deadline, before, after):
        self.assertIsNotNone(deadline, "resolver received no deadline")
        self.assertIsInstance(deadline, float)
        # monotonic + 5.0s: strictly after call start, not in the past,
        # and within a few seconds of the expected future instant.
        self.assertGreater(deadline, before, deadline)
        self.assertLessEqual(deadline, after + 5.0, deadline)
        self.assertGreater(deadline - before, 4.0, deadline)
        self.assertLessEqual(deadline - before, 6.0, deadline)

    def _deadlines_for(self, kind):
        # resolve records ("resolve", recipient, skip_draft, deadline);
        # check_eligible records ("check_eligible", jid, deadline).
        return [c[3] if c[0] == "resolve" else c[2]
                for c in self.resolver.calls if c[0] == kind]

    def test_prepare_passes_future_monotonic_deadline_to_resolve(self):
        before = time.monotonic()
        payload, is_err = self.prepare()
        after = time.monotonic()
        self.assertFalse(is_err, payload)
        self.assertEqual([c[0] for c in self.resolver.calls], ["resolve"])
        for d in self._deadlines_for("resolve"):
            self._assert_future_deadline(d, before, after)

    def test_send_passes_future_monotonic_deadline_to_check_eligible(self):
        self.daemon.set_handler(ok_handler(to=DM_JID))
        p = self.prepare_ok()
        self.resolver.calls.clear()
        before = time.monotonic()
        payload, is_err = self.call("send_message",
                                    {"draft_id": p["draft_id"],
                                     "text_sha256": p["text_sha256"]})
        after = time.monotonic()
        self.assertFalse(is_err, payload)
        self.assertEqual(payload["status"], "accepted", payload)
        self.assertEqual([c[0] for c in self.resolver.calls], ["check_eligible"])
        for d in self._deadlines_for("check_eligible"):
            self._assert_future_deadline(d, before, after)

    def test_skip_send_one_shot_passes_deadline_on_both_paths(self):
        self.daemon.set_handler(ok_handler(to=DM_JID))
        before = time.monotonic()
        payload, is_err = self.call("send_message",
                                    {"recipient": DM_JID, "text": "one shot"},
                                    settings=self.settings(skip=True))
        after = time.monotonic()
        self.assertFalse(is_err, payload)
        self.assertEqual(payload["status"], "accepted", payload)
        kinds = [c[0] for c in self.resolver.calls]
        self.assertEqual(kinds, ["resolve", "check_eligible"], self.resolver.calls)
        for kind in ("resolve", "check_eligible"):
            for d in self._deadlines_for(kind):
                self._assert_future_deadline(d, before, after)


if __name__ == "__main__":
    unittest.main()
