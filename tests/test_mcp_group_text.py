"""Synthetic process-level tests of the shipped stdio MCP entry point."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


class GroupTextMCPTests(unittest.TestCase):
    def rpc(self, requests, config=None):
        packets = "".join(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": args}) + "\n"
                          for i, (method,args) in enumerate(requests, 1))
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        if config:
            env["WHATSAPP_AGENT_CONFIG"] = str(config)
        proc = subprocess.run([sys.executable, "-I", "-B", "./whatsapp_read.py"], cwd=ROOT,
                              input=packets, text=True, capture_output=True, timeout=5, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return [json.loads(line) for line in proc.stdout.splitlines()]

    def test_default_manifest_entry_point_does_not_expose_write_tools(self):
        listing, refused = self.rpc([("tools/list", {}), ("tools/call", {"name": "send_group_text", "arguments": {}})])
        self.assertEqual({t["name"] for t in listing["result"]["tools"]}, {"search", "catch_up"})
        self.assertTrue(refused["result"]["isError"])

    def test_duplicate_group_names_rejected_even_when_ids_differ(self):
        from wand_group_text import parse_group_policy
        groups = [{"jid": "123456789001@g.us", "name": "Synthetic Group"},
                  {"jid": "123456789002@g.us", "name": "synthetic group"}]
        with self.assertRaises(ValueError):
            parse_group_policy({"scope_sha256": "a" * 64, "groups": groups},
                               "a" * 64, groups)


    def test_shipped_claude_entry_point_explicitly_forces_read_only(self):
        manifest = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_bytes())
        entry = manifest["mcpServers"]["whatsapp-read"]
        self.assertIn("--read-only", entry["args"])

    def test_unadmitted_receipt_does_not_claim_approval_was_spent(self):
        from wand_group_text import _valid_receipt
        approval_id, digest = "b" * 32, "a" * 64
        for code in ("authority_revoked", "journal_unverified"):
            with self.subTest(code=code):
                actual = _valid_receipt({
                    "status": "not_admitted", "code": code,
                    "approval_id": approval_id, "approval_sha256": digest,
                }, approval_id, approval_sha=digest)
                self.assertEqual(actual["status"], "not_admitted")
                self.assertEqual(actual["code"], code)
                self.assertIn("fresh owner approval", actual["meaning"])
