"""E2E-1 (spec section 11): trusted tools over a real stdio MCP subprocess.

The server runs as a real stdio subprocess via the pinned bootstrap that
patches only wand_trusted_send.read_platform_uuid (no env or config hook),
against a temp store (wacli schema, WAL) and a fake AF_UNIX daemon on a
short /tmp path. Negative control: same harness without the patch ->
trusted tools not listed and calls return "Unknown tool.".

Cases: prepare, send ("send it" path), status, rejected, altered text
(sha mismatch), duplicate, ambiguous (rejected, is_error=true, exact
section 4 rejection key set, code recipient_ambiguous, non-empty
candidates; not the snapshot error), plus a group and a DM recipient.
Exact structuredContent key sets are asserted for every case.

Product code predates these tests, so they are integration tests:
"retrospective coverage" for each (C2 report records one deliberate
mutation per case group proving each can fail, reverted after capture).
"""
import hashlib
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from e2e_support import (  # noqa: E402
    DM_ALICE, DM_BOB, DM_SAM1, DM_SAM2, GROUP_JID, MESSAGE_ID_OK,
    E2eFixture, bootstrap_patched, bootstrap_unpatched)

ACCEPTED_MEANING = "WhatsApp server accepted; delivery/read not verified"
SNAPSHOT_ERROR = "Stored snapshot unavailable."
NO_VERIFIED = "No verified outcome. Do not resend; check message_status."


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _structured(result):
    return result.get("structuredContent")


def _text_payload(result):
    content = result.get("content") or []
    if not content:
        return None
    try:
        return json.loads(content[0].get("text", ""))
    except Exception:
        return None


class E2eBase(unittest.TestCase):
    skip_draft = False

    def setUp(self):
        self.fx = E2eFixture(skip_draft=self.skip_draft)
        self.addCleanup(self.fx.close)
        self.client = self.fx.start_client(bootstrap_patched())
        self.addCleanup(self.client.close)

    def list_names(self):
        return {t["name"] for t in self.client.list_tools()}

    def assert_trusted_listed(self, names=None):
        names = self.list_names() if names is None else names
        self.assertEqual(names, {"search", "catch_up", "prepare_message",
                                 "send_message", "message_status"})

    def call(self, name, args):
        return self.client.call_tool(name, args)

    def prepare_ok(self, recipient, text):
        result = self.call("prepare_message",
                           {"recipient": recipient, "text": text})
        self.assertIs(result.get("isError"), False, result)
        payload = _structured(result)
        self.assertIsNotNone(payload, result)
        return payload, result

    def assert_key_set(self, payload, expected):
        self.assertEqual(set(payload), set(expected),
                         "key set drift: %s vs %s" % (sorted(payload),
                                                      sorted(expected)))

    def assert_no_snapshot_error(self, result):
        blob = json.dumps(result)
        self.assertNotIn(SNAPSHOT_ERROR, blob, result)
        self.assertNotIn(NO_VERIFIED, blob, result)


class ListingAndNegativeControlTests(E2eBase):
    """Pinned bootstrap lists trusted tools; no patch -> absent + Unknown."""

    def test_patched_bootstrap_lists_trusted_tools(self):
        # retrospective coverage
        self.assert_trusted_listed()

    def test_negative_control_unpatched_hides_trusted_and_unknown_tool(self):
        # retrospective coverage
        with self.fx.start_client(bootstrap_unpatched()) as client:
            names = {t["name"] for t in client.list_tools()}
            self.assertEqual(names, {"search", "catch_up"})
            self.assertFalse({"prepare_message", "send_message",
                              "message_status"} & names)
            for tool, args in (
                    ("prepare_message", {"recipient": "Alice Example",
                                         "text": "hi"}),
                    ("send_message", {"draft_id": "a" * 32,
                                      "text_sha256": "b" * 64}),
                    ("message_status", {"draft_id": "a" * 32})):
                result = client.call_tool(tool, args)
                self.assertIs(result.get("isError"), True, result)
                self.assertEqual(_structured(result),
                                 {"error": "Unknown tool."})
                self.assert_key_set(_structured(result), {"error"})
                self.assertEqual(_text_payload(result),
                                 {"error": "Unknown tool."})
        self.assertEqual(self.fx.daemon.connections, 0)


class PrepareSendStatusTests(E2eBase):
    """prepare -> ("send it") send -> status, for a group and a DM."""

    def _run_flow(self, recipient, jid, typ, name):
        text = "E2E hello for %s" % name
        before = int(__import__("time").time())
        payload, result = self.prepare_ok(recipient, text)
        # Exact prepare key set (section 4.1): recipient carries
        # {jid,type,name,matched_on}; no top-level matched_on.
        self.assert_key_set(payload["recipient"], {"jid", "type", "name", "matched_on"})
        self.assert_key_set(payload, {"draft_id", "recipient",
                                      "text", "text_sha256", "expires_at",
                                      "link_previews"})
        self.assertRegex(payload["draft_id"], r"^[a-f0-9]{32}$")
        self.assertEqual(payload["recipient"]["jid"], jid)
        self.assertEqual(payload["recipient"]["type"], typ)
        self.assertEqual(payload["recipient"]["name"], name)
        self.assertEqual(payload["recipient"]["matched_on"], "full_name"
                         if typ == "dm" else "group_name")
        self.assertEqual(payload["text"], text)
        self.assertEqual(payload["text_sha256"], _sha(text))
        self.assertEqual(payload["link_previews"], "disabled")
        self.assertGreaterEqual(payload["expires_at"], before + 900)
        self.assertLessEqual(payload["expires_at"], before + 905)
        self.assertEqual(payload["expires_at"] % 1, 0)
        self.assertEqual(self.fx.daemon.connections, 0)
        self.assertEqual(_text_payload(result), payload)

        draft_id = payload["draft_id"]
        # "send it" path: the owner instruction covers this exact draft.
        sent = self.call("send_message",
                         {"draft_id": draft_id,
                          "text_sha256": payload["text_sha256"]})
        self.assertIs(sent.get("isError"), False, sent)
        sp = _structured(sent)
        self.assert_key_set(sp, {"status", "draft_id", "message_id", "to",
                                 "meaning"})
        self.assertEqual(sp["status"], "accepted")
        self.assertEqual(sp["draft_id"], draft_id)
        self.assertEqual(sp["message_id"], MESSAGE_ID_OK)
        self.assertEqual(sp["to"], jid)
        self.assertEqual(sp["meaning"], ACCEPTED_MEANING)
        self.assertEqual(_text_payload(sent), sp)
        self.assertEqual(self.fx.daemon.connections, 1)
        req = self.fx.daemon.requests[0]
        self.assertEqual(req["version"], 1)
        self.assertEqual(req["kind"], "text")
        self.assertEqual(req["to"], jid)
        self.assertEqual(req["message"], text)
        self.assertIs(req["no_preview"], True)
        self.assertEqual(req["timeout_ms"], 60000)
        self.assertEqual(req["post_send_wait_ms"], 2000)
        self.assertIn("deadline_unix_ms", req)

        status = self.call("message_status", {"draft_id": draft_id})
        self.assertIs(status.get("isError"), False, status)
        st = _structured(status)
        # Section 4.3 result payload: record outcome -> status; no meaning,
        # no journal_warning.
        self.assert_key_set(st, {"status", "draft_id", "message_id", "to"})
        self.assertEqual(st["status"], "accepted")
        self.assertEqual(st["draft_id"], draft_id)
        self.assertEqual(st["message_id"], MESSAGE_ID_OK)
        self.assertEqual(st["to"], jid)
        self.assertNotIn("meaning", st)
        self.assertNotIn("journal_warning", st)
        self.assertEqual(_text_payload(status), st)
        return payload

    def test_dm_flow_prepare_send_status(self):
        # retrospective coverage
        self._run_flow("Alice Example", DM_ALICE, "dm", "Alice Example")

    def test_group_flow_prepare_send_status(self):
        # retrospective coverage
        self._run_flow("Example Group", GROUP_JID, "group", "Example Group")


class RejectedAlteredDuplicateTests(E2eBase):
    """Rejected (unknown recipient), altered sha, duplicate send."""

    def test_rejected_unknown_recipient_exact_keys_no_connect(self):
        # retrospective coverage
        result = self.call("prepare_message",
                           {"recipient": "Nobody Here", "text": "hi"})
        self.assertIs(result.get("isError"), True, result)
        payload = _structured(result)
        self.assert_key_set(payload, {"status", "code", "reason"})
        self.assertEqual(payload["status"], "rejected")
        self.assertEqual(payload["code"], "recipient_unknown")
        self.assertTrue(payload["reason"])
        self.assert_no_snapshot_error(result)
        self.assertEqual(self.fx.daemon.connections, 0)
        self.assertEqual(self.fx.journal_files(), [])

    def test_altered_text_sha_mismatch_then_corrected_retry_succeeds(self):
        # retrospective coverage
        text = "altered sha case"
        payload, _ = self.prepare_ok("Alice Example", text)
        wrong = _sha("different text")
        bad = self.call("send_message",
                        {"draft_id": payload["draft_id"],
                         "text_sha256": wrong})
        self.assertIs(bad.get("isError"), True, bad)
        bp = _structured(bad)
        self.assert_key_set(bp, {"status", "code", "reason", "draft_id"})
        self.assertEqual(bp["status"], "rejected")
        self.assertEqual(bp["code"], "draft_sha_mismatch")
        self.assertEqual(bp["draft_id"], payload["draft_id"])
        self.assert_no_snapshot_error(bad)
        self.assertEqual(self.fx.daemon.connections, 0)
        # Corrected retry may succeed (section 8.2: draft stays usable).
        good = self.call("send_message",
                         {"draft_id": payload["draft_id"],
                          "text_sha256": payload["text_sha256"]})
        self.assertIs(good.get("isError"), False, good)
        gp = _structured(good)
        self.assertEqual(gp["status"], "accepted")
        self.assert_key_set(gp, {"status", "draft_id", "message_id", "to",
                                 "meaning"})
        self.assertEqual(self.fx.daemon.connections, 1)

    def test_duplicate_send_returns_cached_outcome_no_second_connect(self):
        # retrospective coverage
        payload, _ = self.prepare_ok("Bob Example", "duplicate case")
        args = {"draft_id": payload["draft_id"],
                "text_sha256": payload["text_sha256"]}
        first = self.call("send_message", args)
        self.assertIs(first.get("isError"), False, first)
        fp = _structured(first)
        self.assert_key_set(fp, {"status", "draft_id", "message_id", "to",
                                 "meaning"})
        self.assertEqual(fp["status"], "accepted")
        self.assertEqual(self.fx.daemon.connections, 1)
        second = self.call("send_message", args)
        self.assertIs(second.get("isError"), False, second)
        sp = _structured(second)
        self.assert_key_set(sp, {"status", "draft_id", "message_id", "to",
                                 "meaning"})
        self.assertEqual(sp, fp)
        self.assertNotIn("journal_warning", sp)
        self.assertEqual(self.fx.daemon.connections, 1)

    def test_status_draft_before_send_exact_keys(self):
        # retrospective coverage
        payload, _ = self.prepare_ok("Alice Example", "status draft")
        result = self.call("message_status",
                           {"draft_id": payload["draft_id"]})
        self.assertIs(result.get("isError"), False, result)
        st = _structured(result)
        self.assert_key_set(st, {"status", "draft_id", "expires_at"})
        self.assertEqual(st["status"], "draft")
        self.assertEqual(st["draft_id"], payload["draft_id"])
        self.assertEqual(st["expires_at"], payload["expires_at"])
        self.assertEqual(self.fx.daemon.connections, 0)


class AmbiguousTests(E2eBase):
    """Ambiguous name: pinned rejection, never the snapshot/router error."""

    def test_ambiguous_rejected_exact_keys_candidates_no_connect(self):
        # retrospective coverage
        result = self.call("prepare_message",
                           {"recipient": "Sam Ambiguous",
                            "text": "hello sam"})
        self.assertIs(result.get("isError"), True, result)
        payload = _structured(result)
        self.assertIsNotNone(payload, result)
        # Exact section 4 rejection key set for ambiguous.
        self.assert_key_set(payload,
                            {"status", "code", "reason", "candidates"})
        self.assertEqual(payload["status"], "rejected")
        self.assertEqual(payload["code"], "recipient_ambiguous")
        self.assertTrue(payload["reason"])
        self.assertTrue(payload["candidates"])
        self.assertEqual(len(payload["candidates"]), 2)
        for cand in payload["candidates"]:
            self.assert_key_set(cand, {"name", "type", "jid"})
            self.assertEqual(cand["name"], "Sam Ambiguous")
            self.assertEqual(cand["type"], "dm")
        self.assertEqual({c["jid"] for c in payload["candidates"]},
                         {DM_SAM1, DM_SAM2})
        # Not the snapshot error, not the section 4 router wrap.
        self.assert_no_snapshot_error(result)
        self.assertNotEqual(payload.get("error"), SNAPSHOT_ERROR)
        self.assertEqual(_text_payload(result), payload)
        self.assertEqual(self.fx.daemon.connections, 0)
        self.assertEqual(self.fx.journal_files(), [])


class SkipDraftE2eTests(E2eBase):
    skip_draft = True

    def test_skip_form_send_it_path_accepted_with_draft_id(self):
        # retrospective coverage (extra beyond the brief's case list:
        # proves the one-call {recipient,text} form over stdio too)
        result = self.call("send_message",
                           {"recipient": "Alice Example",
                            "text": "skip draft e2e"})
        self.assertIs(result.get("isError"), False, result)
        payload = _structured(result)
        self.assert_key_set(payload, {"status", "draft_id", "message_id",
                                      "to", "meaning"})
        self.assertEqual(payload["status"], "accepted")
        self.assertRegex(payload["draft_id"], r"^[a-f0-9]{32}$")
        self.assertEqual(payload["to"], DM_ALICE)
        self.assertEqual(self.fx.daemon.connections, 1)
        status = self.call("message_status",
                           {"draft_id": payload["draft_id"]})
        self.assertIs(status.get("isError"), False, status)
        self.assertEqual(_structured(status)["status"], "accepted")


if __name__ == "__main__":
    unittest.main()
