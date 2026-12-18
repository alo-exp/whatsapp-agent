"""Synthetic process-level tests of the shipped stdio MCP entry point."""
import json
import os
from pathlib import Path
import hashlib
import subprocess
import sys
import tempfile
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


    def test_shipped_claude_entry_point_does_not_force_read_only(self):
        manifest = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_bytes())
        entry = manifest["mcpServers"]["whatsapp-read"]
        self.assertNotIn("--read-only", entry["args"])

    def _opted_in_config(self, root):
        """Synthetic opted-in owner config, patterned on the guarded-receiver
        supervision fixture (tests/test_guarded_receiver_supervision.py)."""
        root = Path(root).resolve()
        store = root / "store"; journal = store / "monitoring"; inbox = root / "inbox"
        root.mkdir(mode=0o700, parents=True, exist_ok=True); root.chmod(0o700)
        for d in (store, journal, inbox):
            d.mkdir(mode=0o700); d.chmod(0o700)
        scope = root / "scope.json"
        scope.write_text(json.dumps({"entries": [{"jid": "123456789001@g.us", "name": "Synthetic Group"}]}))
        scope_sha = hashlib.sha256(scope.read_bytes()).hexdigest()
        info = journal.stat()
        policy_path = root / "policy.json"
        policy_raw = json.dumps({
            "journal_directory": str(journal), "journal_device": info.st_dev,
            "journal_inode": info.st_ino, "operator_public_key": "aa" * 32,
            "account": "15550000000@s.whatsapp.net", "to": "",
            "group_text": {"scope_sha256": scope_sha,
                           "groups": [{"jid": "123456789001@g.us", "name": "Synthetic Group"}]},
        }).encode()
        policy_path.write_bytes(policy_raw)
        config = root / "agent-config.json"
        config.write_text(json.dumps({
            "store": str(store), "wacli": "/synthetic/receiver",
            "allowlist": str(scope), "allowlist_sha256": scope_sha,
            "monitoring_dir": str(journal), "acknowledgment_owner": "synthetic",
            "guarded_csv_receiver": {
                "policy_file": str(policy_path),
                "policy_sha256": hashlib.sha256(policy_raw).hexdigest(),
                "receiver_sha256": "a" * 64,
                "text_approval_inbox": str(inbox),
            },
        }))
        for f in (scope, policy_path, config):
            f.chmod(0o600)
        return config

    def _claude_rpc(self, requests, *, config, extra_args=(), cwd=None):
        """Run the shipped Claude manifest command+args (with
        ${CLAUDE_PLUGIN_ROOT} replaced by ROOT) from a different cwd."""
        manifest = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_bytes())
        entry = manifest["mcpServers"]["whatsapp-read"]
        argv = [entry["command"]] + [a.replace("${CLAUDE_PLUGIN_ROOT}", str(ROOT)) for a in entry["args"]] + list(extra_args)
        packets = "".join(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": args}) + "\n"
                          for i, (method, args) in enumerate(requests, 1))
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        if config is not None:
            env["WHATSAPP_AGENT_CONFIG"] = str(config)
        proc = subprocess.run(argv, cwd=str(cwd or ROOT), input=packets, text=True,
                              capture_output=True, timeout=5, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return [json.loads(line) for line in proc.stdout.splitlines()]

    def test_claude_manifest_entry_point_lists_group_tools_when_owner_config_opts_in(self):
        with tempfile.TemporaryDirectory() as td:
            config = self._opted_in_config(Path(td) / "owner")
            other_cwd = Path(td) / "elsewhere"; other_cwd.mkdir(mode=0o700)
            (listing,) = self._claude_rpc([("tools/list", {})], config=config, cwd=other_cwd)
            self.assertEqual({t["name"] for t in listing["result"]["tools"]},
                             {"search", "catch_up", "send_group_text", "group_text_status"})

    def test_read_only_flag_still_hides_group_tools_with_opted_in_config(self):
        with tempfile.TemporaryDirectory() as td:
            config = self._opted_in_config(Path(td) / "owner")
            other_cwd = Path(td) / "elsewhere"; other_cwd.mkdir(mode=0o700)
            listing, refused = self._claude_rpc(
                [("tools/list", {}), ("tools/call", {"name": "send_group_text", "arguments": {}})],
                config=config, extra_args=("--read-only",), cwd=other_cwd)
            self.assertEqual({t["name"] for t in listing["result"]["tools"]}, {"search", "catch_up"})
            result = refused.get("result") or {}
            refuses = bool(result.get("isError")) or "Unknown tool" in json.dumps(refused)
            self.assertTrue(refuses, refused)

    def test_claude_entry_point_stays_closed_with_unset_or_empty_config(self):
        with tempfile.TemporaryDirectory() as td:
            other_cwd = Path(td); other_cwd.mkdir(exist_ok=True)
            for config in (None, ""):
                with self.subTest(config=config):
                    (listing,) = self._claude_rpc([("tools/list", {})], config=config, cwd=other_cwd)
                    self.assertEqual({t["name"] for t in listing["result"]["tools"]}, {"search", "catch_up"})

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
