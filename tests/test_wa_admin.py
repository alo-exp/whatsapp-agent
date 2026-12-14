import json
import os
import pathlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class AdminTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name).resolve()
        self.config = self.root / "agent.json"
        self.scope = self.root / "allowlist.json"
        self.scope.write_bytes((ROOT / 'examples/allowlist.synthetic.json').read_bytes())
        self.scope.chmod(0o600)
        self.store = self.root / "store"
        self.store.mkdir(mode=0o700)
        self.db = self.store / "wacli.db"
        with sqlite3.connect(self.db) as conn:
            conn.execute("CREATE TABLE messages(chat_jid TEXT,msg_id TEXT,ts INTEGER,from_me INTEGER,sender_name TEXT,display_text TEXT,text TEXT,media_caption TEXT,media_type TEXT,edited_ts INTEGER,deleted_at INTEGER,revoked INTEGER,deleted_for_me INTEGER)")
        self.db.chmod(0o600)

    def run_cli(self, *args):
        return subprocess.run([sys.executable, '-I', '-B', str(ROOT/'wa_admin.py'), *args],
                              text=True, capture_output=True, check=False,
                              env={'PATH': os.defpath})

    def setup_cli(self):
        return self.run_cli('setup', '--config', str(self.config), '--store', str(self.store),
                            '--allowlist', str(self.scope), '--wacli', sys.executable)

    def doctor(self, *args):
        result = self.run_cli('doctor', '--config', str(self.config), *args)
        return result.returncode, json.loads(result.stdout)

    def test_setup_exclusively_creates_private_config(self):
        self.assertEqual(self.setup_cli().returncode, 0)
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        before = self.config.read_bytes()
        self.assertNotEqual(self.setup_cli().returncode, 0)
        self.assertEqual(self.config.read_bytes(), before)

    def test_default_dry_run_and_only_explicit_repair(self):
        self.assertEqual(self.setup_cli().returncode, 0)
        self.assertNotEqual(self.doctor()[0], 0)
        target = self.store/'monitoring-private'
        self.assertFalse(target.exists())
        saved = {p: p.read_bytes() for p in (self.config, self.db, self.scope)}
        self.assertEqual(self.doctor('--fix')[0], 0)
        self.assertEqual(target.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.doctor('--fix')[0], 0)
        for p, prior in saved.items():
            self.assertEqual(p.read_bytes(), prior)

    def test_pin_mismatch_and_pause_refuse_repair(self):
        self.assertEqual(self.setup_cli().returncode, 0)
        marker = self.store/'PAUSED-FOR-RESTART'
        marker.touch()
        self.assertNotEqual(self.doctor('--fix')[0], 0)
        self.assertTrue(marker.exists())
        marker.unlink()
        self.scope.write_text('{"entries":[]}')
        code, info = self.doctor('--fix')
        self.assertNotEqual(code, 0)
        self.assertNotIn(str(self.root), json.dumps(info))
        self.assertFalse((self.store/'monitoring-private').exists())

    def test_symlink_monitor_directory_is_never_repaired(self):
        self.assertEqual(self.setup_cli().returncode, 0)
        other = self.root/'other'
        other.mkdir()
        other.chmod(0o755)
        target = self.store/'monitoring-private'
        target.symlink_to(other, target_is_directory=True)
        self.assertNotEqual(self.doctor('--fix')[0], 0)
        self.assertTrue(target.is_symlink())
        self.assertEqual(other.stat().st_mode & 0o777, 0o755)

    def test_invalid_scope_never_writes_setup(self):
        self.scope.write_text('{"entries":[]}')
        self.assertNotEqual(self.setup_cli().returncode, 0)
        self.assertFalse(self.config.exists())

    def test_corrupt_database_is_not_modified(self):
        self.assertEqual(self.setup_cli().returncode, 0)
        self.db.write_bytes(b"not a snapshot")
        code, info = self.doctor('--fix')
        self.assertNotEqual(code, 0)
        self.assertIn({'check': 'store', 'status': 'action', 'detail':
                       'Check snapshot files, permissions and receiver on the authorized host.'}, info['checks'])
        self.assertEqual(self.db.read_bytes(), b"not a snapshot")
        self.assertFalse((self.store/'monitoring-private').exists())

    def test_skill_is_discoverable_without_adding_mcp_tools(self):
        manifest = json.loads((ROOT / '.codex-plugin/plugin.json').read_text())
        skill = ROOT / manifest['skills'] / 'doctor' / 'SKILL.md'
        self.assertIn('name: doctor', skill.read_text())
        self.assertIn('disable-model-invocation: true', skill.read_text())

    def test_setup_refuses_unreadable_snapshot_before_creating_config(self):
        self.db.write_bytes(b"invalid")
        result = self.setup_cli()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("snapshot", result.stderr)
        self.assertFalse(self.config.exists())

    def test_setup_explains_how_to_prepare_missing_config_directory(self):
        self.config = self.root / "new" / "agent.json"
        result = self.setup_cli()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("mkdir -m 700", result.stderr)
        self.assertFalse(self.config.parent.exists())

    def test_doctor_distinguishes_plugin_reads_from_collector_action(self):
        self.assertEqual(self.setup_cli().returncode, 0)
        code, info = self.doctor()
        self.assertNotEqual(code, 0)
        self.assertEqual(info["read_only_snapshot"], "compatible")
        check = next(c for c in info["checks"] if c["check"] == "monitoring")
        self.assertIn("collector", check["detail"])
