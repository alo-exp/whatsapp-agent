import json
from contextlib import closing
import os
import subprocess
import sys
import unittest
from pathlib import Path

from agent_config import ConfigError, load_config, parse_config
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

    def cli(self, cmd, *args, chat="sYNTHETIC grouP", config=None):
        r = subprocess.run(
            [sys.executable, "-I", "-B", str(ROOT / "wand_archive.py"), cmd,
             *(["--chat", chat] if chat is not None else []), *map(str, args)],
            env={**os.environ, "WHATSAPP_AGENT_CONFIG": str(config or self.fx.config)},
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

    def test_resolve_is_metadata_only_and_job_scope_is_separate(self):
        import sqlite3
        with closing(sqlite3.connect(self.fx.db)) as db, db:
            db.execute("CREATE TABLE chats(jid TEXT, kind TEXT, name TEXT)")
            db.executemany("INSERT INTO chats VALUES (?,?,?)", [
                (OUT, "group", "Exact approved by operator"),
                (DM, "dm", "Exact approved by operator"),
                (GROUP, "group", "Private unrelated title"),
            ])
        local = ("--kind", "group", "--confirm-chat", "EXACT APPROVED BY OPERATOR")
        code, answer = self.cli("resolve", *local, chat="Exact approved by operator")
        self.assertEqual(code, 0)
        self.assertEqual(answer["jid"], OUT)
        self.assertNotIn("Private unrelated title", json.dumps(answer))
        original = self.fx.snapshot()
        out = self.fx.root / "dedicated-job"
        cmd = (*local, "--job-dir", out, "--jid", OUT)
        self.assertEqual(self.cli("prepare-job", *cmd, chat="Exact approved by operator")[0], 0)
        self.assertEqual(self.cli("prepare-job", *cmd, chat="Exact approved by operator")[0], 2)
        for path, content in original.items():
            self.assertEqual((self.fx.root / path).read_bytes(), content)
        scope = json.loads((out / "allowlist.json").read_text())
        self.assertEqual([x["jid"] for x in scope["entries"]], [OUT])
        cfg = json.loads((out / "agent.json").read_text())
        self.assertNotEqual(cfg["monitoring_dir"], str(self.fx.monitoring))
        self.assertEqual(out.stat().st_mode & 0o777, 0o700)
        with self.assertRaises(ConfigError):
            load_config(out / "agent.json")
        with self.assertRaises(ConfigError):
            parse_config((out / "agent.json").read_bytes())
        code, result = self.cli("coverage", config=out / "agent.json",
                                chat="Exact approved by operator")
        self.assertEqual(code, 0)
        self.assertEqual(result["stored_count"], 1)
        self.assertNotEqual(self.cli("coverage", config=out / "agent.json",
                                     chat="Synthetic group")[0], 0)

    def test_resolve_rejects_ambiguous_groups_and_mismatched_confirmation(self):
        import sqlite3
        with closing(sqlite3.connect(self.fx.db)) as db, db:
            db.execute("CREATE TABLE chats(jid TEXT, kind TEXT, name TEXT)")
            db.executemany("INSERT INTO chats VALUES (?,?,?)", [
                (OUT, "group", "Exact"), (GROUP, "group", "EXACT"),
            ])
        self.assertEqual(self.cli("resolve", "--kind", "group", "--confirm-chat", "exact",
                                  chat="Exact"), (2, {"error": "ambiguous_exact_group"}))
        self.assertEqual(self.cli("resolve", "--kind", "group", "--confirm-chat", "different",
                                  chat="Exact"), (2, {"error": "exact_confirmation_required"}))

    def test_archive_includes_quote_id_from_schema(self):
        import sqlite3
        with closing(sqlite3.connect(self.fx.db)) as db, db:
            db.execute("ALTER TABLE messages ADD COLUMN quoted_msg_id TEXT")
            db.execute("UPDATE messages SET quoted_msg_id='SYNTHETIC-ID' WHERE rowid=1")
        start = self.fx.now - 4000000
        code, out = self.cli("read", "--start", start, "--end", start+6, "--through-rowid", 3)
        self.assertEqual(code, 0)
        self.assertEqual(out["messages"][0]["quoted_msg_id"], "SYNTHETIC-ID")

    def test_snapshot_identity_rejects_replacement(self):
        import shutil
        cap, cover = self.cli("coverage")
        self.assertEqual(cap, 0)
        token = cover["store_identity"]
        start = self.fx.now - 4000000
        args = ("--start", start, "--end", start+6, "--through-rowid", cover["snapshot_rowid"],
                "--expect-store-identity", token)
        self.assertEqual(self.cli("read", *args)[0], 0)
        self.fx.db.rename(self.fx.db.with_name("old.db"))
        shutil.copy2(self.fx.db.with_name("old.db"), self.fx.db)
        before = self.fx.snapshot()
        self.assertEqual(self.cli("read", *args), (2, {"error": "store_identity_mismatch"}))
        self.assertEqual(self.cli("message", "--rowid", 1, "--through-rowid", cover["snapshot_rowid"],
                                  "--expect-store-identity", token),
                         (2, {"error": "store_identity_mismatch"}))
        self.assertNotEqual(self.cli("coverage")[1]["store_identity"], token)
        self.assertEqual(self.fx.snapshot(), before)

    def test_reaction_and_media_metadata_do_not_open_files(self):
        import sqlite3
        with closing(sqlite3.connect(self.fx.db)) as db, db:
            for column in ("reaction_to_id", "reaction_emoji", "filename"):
                db.execute(f"ALTER TABLE messages ADD COLUMN {column} TEXT")
            db.execute("UPDATE messages SET reaction_to_id=?,reaction_emoji=?,media_type=?,filename=? WHERE rowid=1",
                       ("synthetic-target", "✅", "document", "/private/hidden/synthetic.txt"))
        before = self.fx.snapshot()
        start = self.fx.now - 4000000
        code, out = self.cli("read", "--start", start, "--end", start+6, "--through-rowid", 3)
        self.assertEqual(code, 0)
        row = out["messages"][0]
        self.assertEqual(row["reaction_to_id"], "synthetic-target")
        self.assertEqual(row["reaction_emoji"], "✅")
        self.assertEqual(row["media_type"], "document")
        self.assertEqual(row["filename"], "synthetic.txt")
        self.assertNotIn("/private/hidden", json.dumps(out))
        self.assertEqual(self.fx.snapshot(), before)
