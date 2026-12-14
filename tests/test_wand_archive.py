import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from test_whatsapp_read import DM, GROUP, OUT, Fixture

ROOT = Path(__file__).resolve().parents[1]


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.tmp.cleanup)
        for i, ago in enumerate((4000000, 4000000, 3999995)):
            self.fx.add(GROUP, f"old-{i}", text="x" * 24000 if not i else "synthetic",
                        ago=ago)
        self.fx.add(GROUP, "revoked", ago=5000000, revoked=1)
        self.fx.add(OUT, "unapproved", ago=4100000)
        self.fx.add(DM, "other", ago=4100000)

    def cli(self, cmd, *args, chat="sYNTHETIC grouP"):
        r = subprocess.run(
            [sys.executable, "-I", "-B", str(ROOT / "wand_archive.py"), cmd,
             *(["--chat", chat] if chat is not None else []), *map(str, args)],
            env={**os.environ, "WHATSAPP_AGENT_CONFIG": str(self.fx.config)},
            capture_output=True, text=True, check=False)
        return r.returncode, json.loads(r.stdout)

    def test_windows_paging_and_content_continuation(self):
        before = self.fx.snapshot()
        code, cov = self.cli("coverage")
        self.assertEqual(code, 0)
        since = self.fx.now - 4000000
        cap = cov["snapshot_rowid"]
        self.assertEqual((cov["earliest_ts"], cov["latest_ts"]), (since, since+5))
        common = ("--start", since, "--end", since+5, "--through-rowid", cap)
        code, one = self.cli("read", *common, "--limit", 1)
        self.assertEqual(code, 0)
        self.assertEqual([m["msg_id"] for m in one["messages"]], ["old-0"])
        row = one["messages"][0]
        self.assertTrue(row["text_truncated"])
        body, offset = row["text"], len(row["text"])
        while offset is not None:
            code, tail = self.cli("message", "--rowid", row["rowid"], "--through-rowid", cap,
                                  "--offset", offset)
            self.assertEqual(code, 0)
            body += tail["text"]
            offset = tail["next_offset"]
        self.assertEqual(body, "x" * 24000)
        self.assertFalse(tail["text_truncated"])
        _, two = self.cli("read", *common, "--after-rowid", one["next_after_rowid"])
        self.assertEqual([m["msg_id"] for m in two["messages"]], ["old-1"])
        self.assertIsNone(two["next_after_rowid"])
        self.assertEqual(before, self.fx.snapshot())

    def test_scope_is_exact_and_ambiguity_redacts_names(self):
        code, out = self.cli("coverage", chat="Synthetic")
        self.assertNotEqual(code, 0)
        self.assertNotIn("Synthetic colleague", json.dumps(out))
        self.fx.write_scope([{"jid": GROUP, "name": "Same"}, {"jid": DM, "name": "sAME"}])
        self.fx.write_config()
        code, out = self.cli("coverage", chat="same")
        self.assertNotEqual(code, 0)
        self.assertEqual(out["error"], "ambiguous_approved_chat")

    def test_only_exact_approved_jid_is_eligible(self):
        code, out = self.cli("coverage", "--jid", GROUP, chat=None)
        self.assertEqual(code, 0)
        self.assertEqual(out["stored_count"], 3)
        self.assertEqual(out["chat_name"], "Synthetic group")
        code, out = self.cli("coverage", "--jid", OUT, chat=None)
        self.assertNotEqual(code, 0)
        self.assertEqual(out["error"], "unknown_approved_chat")

    def test_invalid_windows_and_cross_chat_row_cannot_be_read(self):
        boundary = self.fx.now - 4000000
        self.assertNotEqual(self.cli("read", "--start", 0, "--end", boundary,
                                    "--through-rowid", 100)[0], 0)
        self.assertNotEqual(self.cli("message", "--rowid", 6, "--through-rowid", 100)[0], 0)
        _, cov = self.cli("coverage")
        self.fx.add(GROUP, "later-insert", ago=3999999)
        _, page = self.cli("read", "--start", boundary, "--end", boundary+6,
                           "--through-rowid", cov["snapshot_rowid"])
        self.assertNotIn("later-insert", [r["msg_id"] for r in page["messages"]])
