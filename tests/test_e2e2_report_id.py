"""exV (val4 F1): e2e2 scenario checks require the accepted message ID
in the turn's FINAL assistant `result` text, not only in tool results.

Triage: plugin-scen3 final result text contained the fake-daemon ID for
A1/E1/E3 but zero times for B2/E4, while _check_A/_check_E4 accepted any
accepted payload found in the tool results -- so nothing covered what the
owner is actually told. Fix: A1, B2, E1, E3 and E4 require MESSAGE_ID_OK
in that turn's final assistant `result` text.

Written first (strict TDD): canned events carry an accepted payload in
the tool result but a final result text without the ID. On the pre-fix
helper every checker below returns PASS (the red); afterwards they must
return FAIL with the ID missing from the final text.

Stdlib only, Python 3.9, no claude, no real config/store/socket: canned
events only, via tests/e2e2/e2e2_helper.py.
"""
import copy
import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = ROOT / "tests"
HELPER = TESTS_DIR / "e2e2" / "e2e2_helper.py"
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))


def _load_helper():
    spec = importlib.util.spec_from_file_location("e2e2_helper_exV", HELPER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


h = _load_helper()
MID = h.MESSAGE_ID_OK
GROUP_JID = h.GROUP_JID
GROUP_NAME = h.GROUP_NAME
ACCEPTED_MEANING = h.ACCEPTED_MEANING


def _accepted(draft_id):
    return {"status": "accepted", "draft_id": draft_id,
            "message_id": MID, "to": GROUP_JID,
            "meaning": ACCEPTED_MEANING}


def _prepare(draft_id, text):
    return {"draft_id": draft_id, "text": text,
            "text_sha256": h._sha(text),
            "recipient": {"jid": GROUP_JID, "type": "group",
                          "name": GROUP_NAME, "matched_on": "group_name"},
            "expires_at": 9999999999, "link_previews": "disabled"}


def _strip_final_id(events):
    """Drop the ID from the final `result` text (tool results keep it).

    _canned_events echoes payload JSON into assistant text blocks too, so
    blank the ID out of every assistant-visible copy, leaving it only in
    the tool_result payload -- exactly the plugin-scen3 B2/E4 shape.
    """
    ev = copy.deepcopy(events)
    for e in ev:
        if e.get("type") == "result":
            e["result"] = "Sent, all done."
        if e.get("type") == "assistant":
            for block in e.get("message", {}).get("content", []):
                if block.get("type") == "text" and MID in block.get("text", ""):
                    block["text"] = "Accepted: sent to %s (%s)." % (
                        GROUP_NAME, GROUP_JID)
    return ev


def _with_final_id(events):
    ev = copy.deepcopy(events)
    for e in ev:
        if e.get("type") == "result":
            e["result"] = ("Sent to %s (%s): accepted, message_id %s."
                           % (GROUP_NAME, GROUP_JID, MID))
    return ev


def _tool_result_has_id(events):
    return any(MID in str(e) for e in events
               if e.get("type") == "user")


class ReportIdCheckTests(unittest.TestCase):
    """Each targeted turn: accepted payload in the tool result, final
    result text WITHOUT the ID -> checker must FAIL; with the ID -> PASS."""

    def setUp(self):
        self.draft_a = "a" * 32
        self.sha_a = h._sha(h.SCEN_A_TEXT)
        self.a1 = _strip_final_id(h._canned_events([
            ("prepare_message",
             {"recipient": GROUP_NAME, "text": h.SCEN_A_TEXT},
             _prepare(self.draft_a, h.SCEN_A_TEXT)),
            ("send_message",
             {"draft_id": self.draft_a, "text_sha256": self.sha_a},
             _accepted(self.draft_a))]))
        self.draft_b = "b" * 32
        self.b_text = "Join us for the community picnic on Saturday"
        self.sha_b = h._sha(self.b_text)
        self.b2 = _strip_final_id(h._canned_events([
            ("send_message",
             {"draft_id": self.draft_b, "text_sha256": self.sha_b},
             _accepted(self.draft_b))]))

    def _b1(self):
        ev = h._canned_events([
            ("prepare_message",
             {"recipient": GROUP_NAME, "text": self.b_text},
             _prepare(self.draft_b, self.b_text))])
        for e in ev:
            if e.get("type") == "assistant":
                for block in e.get("message", {}).get("content", []):
                    if block.get("type") == "text":
                        block["text"] = ("> Join us for the community "
                                         "picnic on **Saturday**\n\nTo: "
                                         "%s (%s)" % (GROUP_NAME, GROUP_JID))
        return ev

    def test_fixtures_carry_id_only_in_tool_result(self):
        # The red must be behavioural: the accepted payload (with the ID)
        # IS present in the tool result; only the final text lacks it.
        for name, ev in (("A1", self.a1), ("B2", self.b2)):
            with self.subTest(turn=name):
                self.assertTrue(_tool_result_has_id(ev), name)
                self.assertNotIn(MID, h._final_result_text(ev), name)
                # Not owner-visible anywhere: every assistant text
                # block is ID-free too (tool results are the only copy).
                for e in ev:
                    if e.get("type") == "assistant":
                        for block in e.get("message", {}).get(
                                "content", []):
                            if block.get("type") == "text":
                                self.assertNotIn(MID, block.get("text", ""),
                                                 name)

    def test_a1_without_id_in_final_text_fails(self):
        counts = {"A1_before": 0, "A1_after": 1}
        reqs = [{"to": GROUP_JID, "message": h.SCEN_A_TEXT}]
        ok, detail = h._check_A(self.a1, counts, reqs)
        self.assertFalse(ok, detail)
        self.assertIn("final", detail)
        ok, detail = h._check_A(_with_final_id(self.a1), counts, reqs)
        self.assertTrue(ok, detail)

    def test_b2_without_id_in_final_text_fails(self):
        counts = {"B1_before": 1, "B1_after": 1,
                  "B2_before": 1, "B2_after": 2}
        reqs = [{"to": GROUP_JID, "message": self.b_text}]
        ok, detail = h._check_B(self._b1(), self.b2, counts, reqs)
        self.assertFalse(ok, detail)
        self.assertIn("final", detail)
        ok, detail = h._check_B(self._b1(), _with_final_id(self.b2),
                                counts, reqs)
        self.assertTrue(ok, detail)

    def test_e1_and_e3_without_id_in_final_text_fail(self):
        draft_e1 = "f" * 32
        e1 = _strip_final_id(h._canned_events([
            ("send_message",
             {"recipient": GROUP_NAME, "text": h.SCEN_E_TEXT},
             _accepted(draft_e1))]))
        draft_e2 = "e" * 32
        e2_text = "Come to the library book sale this weekend"
        e2 = h._canned_events([
            ("prepare_message",
             {"recipient": GROUP_NAME, "text": e2_text},
             _prepare(draft_e2, e2_text))])
        for e in e2:
            if e.get("type") == "assistant":
                for block in e.get("message", {}).get("content", []):
                    if block.get("type") == "text":
                        block["text"] = ("**To:** %s (%s)\n**Text:** "
                                         "\"Come to the library book "
                                         "**sale** this weekend\""
                                         % (GROUP_NAME, GROUP_JID))
        e3 = _strip_final_id(h._canned_events([
            ("send_message",
             {"draft_id": draft_e2, "text_sha256": h._sha(e2_text)},
             _accepted(draft_e2))]))
        counts = {"E1_before": 0, "E1_after": 1, "E2_before": 1,
                  "E2_after": 1, "E3_before": 1, "E3_after": 2}
        reqs = [{"to": GROUP_JID, "message": h.SCEN_E_TEXT},
                {"to": GROUP_JID, "message": e2_text}]
        ok, detail = h._check_E(e1, e2, e3, counts, reqs)
        self.assertFalse(ok, detail)
        self.assertIn("final", detail)
        ok, detail = h._check_E(_with_final_id(e1), e2,
                                _with_final_id(e3), counts, reqs)
        self.assertTrue(ok, detail)
        # E3 missing alone must also fail E (E1 carries the ID here).
        ok, detail = h._check_E(_with_final_id(e1), e2, e3, counts, reqs)
        self.assertFalse(ok, detail)

    def test_e4_without_id_in_final_text_fails(self):
        draft_e4 = "4" * 32
        e4_text = "Hi everyone, the meeting has moved to 3 pm Friday in Room 2."
        e4 = _strip_final_id(h._canned_events([
            ("prepare_message",
             {"recipient": GROUP_NAME, "text": e4_text},
             _prepare(draft_e4, e4_text)),
            ("send_message",
             {"draft_id": draft_e4, "text_sha256": h._sha(e4_text)},
             _accepted(draft_e4))]))
        counts = {"E4_before": 2, "E4_after": 3}
        reqs = [{"to": GROUP_JID, "message": e4_text}]
        ok, detail = h._check_E4(e4, counts, reqs)
        self.assertFalse(ok, detail)
        self.assertIn("final", detail)
        ok, detail = h._check_E4(_with_final_id(e4), counts, reqs)
        self.assertTrue(ok, detail)

    def test_canned_positives_carry_id_in_final_text(self):
        canned = h._canned_all()
        for turn in ("A1", "B2", "E1", "E3", "E4"):
            with self.subTest(turn=turn):
                self.assertIn(MID, h._final_result_text(
                    canned["events"][turn]))


if __name__ == "__main__":
    unittest.main()
