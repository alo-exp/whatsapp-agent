"""exV (val4 F1): after an accepted send the owner must be told the ID.

Cycle 1: SEND_DESCRIPTION, INSTRUCTIONS and INSTRUCTIONS_SKIP_ON each
carry the sentence "After an accepted send, tell the owner the
message_id, the recipient (name, JID) and the outcome." (triage Fix 1).
On the pre-fix tree none of the three mentions `message_id`, so these
fail on assertion, not import error.

Stdlib only, Python 3.9, no claude, no real config/store/socket.
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import wand_trusted_send as t  # noqa: E402

REPORT_SENTENCE = ("After an accepted send, tell the owner the "
                   "message_id, the recipient (name, JID) and the outcome.")


class ReportIdStringTests(unittest.TestCase):
    def test_all_three_strings_carry_report_sentence(self):
        for name in ("SEND_DESCRIPTION", "INSTRUCTIONS",
                     "INSTRUCTIONS_SKIP_ON"):
            text = getattr(t, name)
            with self.subTest(string=name):
                self.assertIn("message_id", text)
                self.assertIn("accepted", text)
                self.assertIn(REPORT_SENTENCE, text)

    def test_sentence_names_recipient_and_outcome(self):
        for name in ("SEND_DESCRIPTION", "INSTRUCTIONS",
                     "INSTRUCTIONS_SKIP_ON"):
            text = getattr(t, name)
            with self.subTest(string=name):
                self.assertIn("recipient (name, JID)", text)
                self.assertIn("outcome", text)


if __name__ == "__main__":
    unittest.main()
