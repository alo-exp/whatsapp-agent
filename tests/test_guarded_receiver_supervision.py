import json
import os
from pathlib import Path
import tempfile
import unittest

from receiver_supervisor import receiver_command


class GuardedSupervisionTests(unittest.TestCase):
    def test_default_launch_byte_for_byte(self):
        store = Path("/private/configured-store")
        self.assertEqual(receiver_command(store, "/stock/wacli"), [
            "/stock/wacli", "--events", "--store", str(store), "sync", "--follow",
            "--download-media", "--presence-mode", "normal", "--max-messages", "0",
            "--max-reconnect", "0", "--stale-threshold", "2m",
        ])

    def test_guarded_launch_contains_only_pinned_descriptors(self):
        store = Path("/private/configured-store")
        from guarded_receiver_config import guarded_receiver_args
        args = guarded_receiver_args(31, 32, store / "monitoring", 33)
        self.assertEqual(receiver_command(store, "/approved/candidate", guarded=args)[-8:], [
            "--wand-guarded-csv-policy-fd", "31", "--wand-guarded-csv-journal-fd", "32",
            "--wand-guarded-csv-monitoring-dir", str(store / "monitoring"),
            "--wand-guarded-authority-fd", "33",
        ])

    def test_replaced_journal_fails_but_never_writes_replacement(self):
        from guarded_journal import open_journal
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            target = root / "monitoring"
            target.mkdir(0o700)
            with open_journal(target) as journal:
                self.assertTrue(journal.is_current())
                target.rename(root / "detached")
                target.mkdir(0o700)
                self.assertFalse(journal.is_current())
                with self.assertRaises(ValueError):
                    journal.create("reserved.intent", {"status": "reserved"})
            self.assertEqual(list(target.iterdir()), [])

    def test_guarded_policy_pin_and_snapshot_are_fail_closed(self):
        import hashlib
        import subprocess
        from unittest.mock import Mock
        from agent_config import load_config
        from guarded_receiver_config import TEXT_VERSION, guarded_launch
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            store = root / "store"
            store.mkdir(0o700)
            journal = store / "monitoring"
            journal.mkdir(0o700)
            scope = root / "scope.json"
            scope.write_text(json.dumps({"entries": [{"jid": "15550001001@s.whatsapp.net", "name": "Synthetic"}]}))
            receiver = root / "receiver"
            receiver.write_bytes(b"synthetic executable")
            receiver.chmod(0o700)
            policy = root / "policy.json"
            peer_stat = journal.stat()
            raw = json.dumps({"journal_directory": str(journal), "journal_device": peer_stat.st_dev,
                              "journal_inode": peer_stat.st_ino, "operator_public_key": "84" * 32,
                              "account": "15550000000@s.whatsapp.net", "to": "15550001001@s.whatsapp.net"}).encode()
            policy.write_bytes(raw)
            for f in (scope, policy):
                f.chmod(0o600)
            file = root / "agent-config.json"
            file.write_text(json.dumps({"store": str(store), "wacli": str(receiver),
                "allowlist": str(scope), "allowlist_sha256": hashlib.sha256(scope.read_bytes()).hexdigest(),
                "monitoring_dir": str(journal), "acknowledgment_owner": "synthetic",
                "guarded_csv_receiver": {"policy_file": str(policy), "policy_sha256": hashlib.sha256(raw).hexdigest(),
                                         "receiver_sha256": hashlib.sha256(receiver.read_bytes()).hexdigest()}}))
            file.chmod(0o600)
            settings = load_config(file)
            probe = Mock(return_value=subprocess.CompletedProcess([], 0, TEXT_VERSION, b""))
            with guarded_launch(settings, {}, probe=probe) as (flags, fds):
                self.assertEqual(flags[1::2], (str(fds[0]), str(fds[1]), str(journal), str(fds[2])))
                self.assertEqual({entry["kind"] for entry in json.loads(os.pread(fds[2], 16384, 0))["files"]},
                                 {"config", "policy", "allowlist"})
                self.assertEqual(os.pread(fds[0], 4096, 0), raw)
                self.assertEqual(os.fstat(fds[1]).st_ino, peer_stat.st_ino)
                policy.write_bytes(b"replaced policy must not reach the child")
                self.assertEqual(os.pread(fds[0], 4096, 0), raw)
            probe.reset_mock()
            with self.assertRaises(ValueError), guarded_launch(settings, {}, probe=probe):
                self.fail("changed policy was passed to a child")
            probe.assert_not_called()
            policy.write_bytes(raw)
            journal.rename(store / "previous-monitoring")
            journal.mkdir(0o700)
            with self.assertRaises(ValueError), guarded_launch(settings, {}, probe=probe):
                self.fail("changed journal was passed to a child")
            probe.assert_not_called()

    def test_actual_supervisor_opt_in_never_launches_without_valid_fds(self):
        import hashlib
        from agent_config import load_config
        from receiver_supervisor import Supervisor
        class Child:
            pid = 999
            def poll(self):
                return 0
            def wait(self, timeout=None):
                return 0

        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            store = root / "store"
            store.mkdir(0o700)
            journal = store / "monitor"
            journal.mkdir(0o700)
            scope = root / "scope"
            policy = root / "policy"
            executable = root / "candidate"
            executable.write_text("#!/bin/sh\nprintf 'wacli 0.20.0-wand-guarded-csv.4\\n'\n")
            executable.chmod(0o700)
            scope.write_text(json.dumps({"entries": [{"jid": "15550001001@s.whatsapp.net", "name": "Synthetic"}]}))
            st = journal.stat()
            raw = json.dumps({"journal_directory":str(journal), "journal_device":st.st_dev,
                              "journal_inode":st.st_ino, "account":"15550000000@s.whatsapp.net",
                              "to":"15550001001@s.whatsapp.net","operator_public_key":"ab"*32}).encode()
            policy.write_bytes(raw)
            for path in (policy, scope):
                path.chmod(0o600)
            configuration = {"store":str(store), "wacli":str(executable), "monitoring_dir":str(journal),
                             "allowlist":str(scope),"allowlist_sha256":hashlib.sha256(scope.read_bytes()).hexdigest(),
                             "acknowledgment_owner":"synthetic","storage_limit_bytes":None,
                             "guarded_csv_receiver":{"policy_file":str(policy),
                                                     "policy_sha256":hashlib.sha256(raw).hexdigest(),
                                                     "receiver_sha256":hashlib.sha256(executable.read_bytes()).hexdigest()}}
            file = root / "agent-config.json"
            file.write_text(json.dumps(configuration))
            file.chmod(0o600)
            settings = load_config(file)
            captured = []
            def launch(argv, **kwargs):
                self.assertNotIn("--wand-guarded-csv-policy", argv)
                self.assertIn("--wand-guarded-csv-policy-fd", argv)
                policy_fd, journal_fd, authority_fd = kwargs["pass_fds"]
                self.assertEqual(json.loads(os.pread(authority_fd, 16384, 0))["files"][0]["path"], str(file))
                self.assertEqual(os.pread(policy_fd, 4096, 0), raw)
                self.assertEqual(os.fstat(journal_fd).st_ino, st.st_ino)
                captured.append(tuple(argv))
                return Child()
            def doctor():
                return {"authenticated":True,"session_revoked":False,"lock_held":False}
            self.assertEqual(Supervisor(settings=settings, doctor=doctor, launch=launch).run(), 0)
            self.assertEqual(len(captured), 1)
            policy.write_bytes(b"tampered")
            self.assertEqual(Supervisor(settings=settings, doctor=doctor, launch=launch).run(), 0)
            self.assertEqual(len(captured), 1)
            self.assertTrue((store / "RECEIVER-SUPERVISOR-HALTED.json").is_file())
