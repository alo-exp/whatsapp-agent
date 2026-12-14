"""Synthetic owner-terminal proof; no real key, network, group or text."""
import importlib.util
from pathlib import Path
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "wacli-group-text" / "owner-sign.py"
spec = importlib.util.spec_from_file_location("owner_group_sign", SCRIPT)
signer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(signer)

PIN = {"store": "/synthetic/store", "account": "15550000001@s.whatsapp.net",
       "scope_sha256": "a" * 64, "group_jid": "123456789012@g.us", "group_name": "Synthetic Group"}
REVIEW = dict(PIN, status="verified", authority_sha256="b" * 64, participant_version_id="P1",
              allow_no_preview=False)
POLICY = dict(PIN, operator_public_key="a" * 64)
DRAFT = b"Synthetic exact draft\nhttps://example.org/synthetic\n"


class Terminal:
    def __init__(self, response):
        self.response = response
        self.output = ""
        self.questions = 0

    def write(self, value):
        self.output += value

    def flush(self):
        pass

    def readline(self, _limit):
        self.questions += 1
        return self.response


class SignerTests(unittest.TestCase):
    def consent(self, term, *, review=REVIEW, policy=POLICY, no_preview=False):
        return signer.prepared_consent(review, policy, DRAFT, no_preview=no_preview, terminal=term,
                                       now=1234567890, id_factory=lambda n: "a" * (n * 2))

    def test_default_previews_exact_text_and_needs_action_time_yes(self):
        term = Terminal("SEND AAAAAAAA\n")
        approved = self.consent(term)
        self.assertIn(DRAFT.decode(), term.output)
        self.assertIn(PIN["group_name"], term.output)
        self.assertIn(PIN["group_jid"], term.output)
        self.assertIn(PIN["account"], term.output)
        self.assertEqual(approved["consent_mode"], "full_preview")
        self.assertEqual(term.questions, 1)
        for fake in ("yes\n", "SEND WITHOUT PREVIEW AAAAAAAA\n", "\n"):
            with self.subTest(fake=fake), self.assertRaises(ValueError):
                self.consent(Terminal(fake))

    def test_no_preview_requires_two_explicit_policies_and_distinct_confirmation(self):
        true_review = dict(REVIEW, allow_no_preview=True)
        true_policy = dict(POLICY, allow_no_preview=True)
        for peer, guard in ((REVIEW, POLICY), (true_review, POLICY), (REVIEW, true_policy)):
            term = Terminal("SEND WITHOUT PREVIEW AAAAAAAA\n")
            with self.assertRaises(ValueError):
                self.consent(term, review=peer, policy=guard, no_preview=True)
            self.assertEqual(term.questions, 0)
        with self.assertRaises(ValueError):
            self.consent(Terminal("SEND AAAAAAAA\n"), review=true_review, policy=true_policy, no_preview=True)
        term = Terminal("SEND WITHOUT PREVIEW AAAAAAAA\n")
        result = self.consent(term, review=true_review, policy=true_policy, no_preview=True)
        self.assertNotIn(DRAFT.decode(), term.output)
        self.assertIn("WARNING:", term.output)
        self.assertIn(PIN["account"], term.output)
        self.assertIn(PIN["group_jid"], term.output)
        self.assertIn(PIN["group_name"], term.output)
        self.assertEqual(term.questions, 1)
        self.assertEqual(result["consent_mode"], "no_preview")
        self.assertEqual(result["authority_sha256"], REVIEW["authority_sha256"])

    def test_control_characters_cannot_hide_the_full_preview_or_forge_consent(self):
        for body in (b"visible\x1b[2Jnot visible", b"same\rreplace", "bidi\u202efalse".encode()):
            term = Terminal("SEND AAAAAAAA\n")
            with self.assertRaises(ValueError):
                signer.prepared_consent(REVIEW, POLICY, body, no_preview=False,
                                        terminal=term, now=1234567890, id_factory=lambda n:"a"*(n*2))
            self.assertEqual(term.questions, 0)

    def test_independent_cli_without_controlling_tty_cannot_sign(self):
        import os
        import subprocess
        import sys
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            outbox = root / "out"
            outbox.mkdir(0o700)
            for name, data in {"review":dict(success=True,data=REVIEW),
                               "signer":POLICY,"key":"disposable-invalid-synthetic-key"}.items():
                import json
                file = root / name
                file.write_text(json.dumps(data))
                file.chmod(0o600)
            (root / "text").write_bytes(DRAFT)
            (root / "text").chmod(0o600)
            proc = subprocess.run([sys.executable,"-I","-B",str(SCRIPT),"--review-file",str(root/"review"),
                                   "--signer-policy",str(root/"signer"),"--private-key",str(root/"key"),
                                   "--text-file",str(root/"text"),"--owner-outbox",str(outbox),
                                   "--openssl","/usr/bin/false"], input="SEND AAAAAAAA\n",
                                  start_new_session=True, text=True, capture_output=True, timeout=5)
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual(list(outbox.iterdir()), [])
