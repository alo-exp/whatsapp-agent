import tempfile
import unittest
from pathlib import Path
from wand_send_csv import read_private, authorization, valid_dm

class DeliveryTests(unittest.TestCase):
    def test_groups_refused(self):
        self.assertFalse(valid_dm("123456789@g.us"))
        self.assertTrue(valid_dm("15550001001@s.whatsapp.net"))

    def test_binding(self):
        args = ("15550001001@s.whatsapp.net", b"a,b\n", "a.csv", "caption")
        self.assertNotEqual(authorization(*args), authorization(*args[:-1], "changed"))

    def test_symlink_refused(self):
        with tempfile.TemporaryDirectory() as root:
            p = Path(root) / "a"
            p.write_bytes(b"a")
            p.chmod(0o600)
            self.assertEqual(read_private(p, 100), b"a")
            link = p.with_suffix(".link")
            link.symlink_to(p)
            with self.assertRaises((OSError, ValueError)):
                read_private(link, 100)

    def test_authorized_only_and_never_retry(self):
        import argparse
        import hashlib
        import json
        import os
        import subprocess
        from unittest.mock import patch
        from wand_send_csv import run
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = root / "store"
            store.mkdir(mode=0o700)
            monitor = store / "monitor"
            monitor.mkdir(mode=0o700)
            to = "15550001001@s.whatsapp.net"
            scope = root / "scope.json"
            scope.write_text(json.dumps({"entries": [{"jid": to, "name": "Synthetic"}]}))
            cfg = root / "config"
            cfg.write_text(json.dumps({"store": str(store), "wacli": "/synthetic/wacli",
                                       "allowlist": str(scope), "monitoring_dir": str(monitor),
                                       "allowlist_sha256": hashlib.sha256(scope.read_bytes()).hexdigest(),
                                       "acknowledgment_owner": "primary"}))
            csv = root / "tasks.csv"
            csv.write_text("Task\nOne\n")
            caption = root / "caption"
            caption.write_text("Synthetic caption")
            for file in (scope, cfg, csv, caption):
                file.chmod(0o600)
            args = argparse.Namespace(command="plan", config=cfg, to=to, file=csv,
                                      filename="tasks.csv", caption_file=caption, approve=None)
            with patch("wand_send_csv.subprocess.run") as call:
                args.approve = run(args)["approval"]
                call.assert_not_called()
                args.command = "send"
                with patch.dict(os.environ, {"WAND_ENABLE_PRIVATE_CSV_SEND": "0"}):
                    with self.assertRaises(ValueError):
                        run(args)
                call.assert_not_called()
                with patch.dict(os.environ, {"WAND_ENABLE_PRIVATE_CSV_SEND": "1"}):
                    doc = subprocess.CompletedProcess([], 0, b'{"data":{"authenticated":true,"lock_held":false}}')
                    call.side_effect = [doc, subprocess.CompletedProcess([], 1, b""), doc]
                    self.assertEqual(run(args)["status"], "uncertain")
                    with self.assertRaises(FileExistsError):
                        run(args)
                self.assertEqual(sum("send" in c.args[0] for c in call.call_args_list), 1)
