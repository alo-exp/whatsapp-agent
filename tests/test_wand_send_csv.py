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
                    health = {"authenticated": True, "lock_held": False, "session_revoked": False,
                              "connected": False, "store_dir": str(store)}
                    def report(payload):
                        return subprocess.CompletedProcess([], 0, json.dumps(
                            {"success": True, "data": payload}).encode())
                    doc = report(health)
                    call.return_value = report(dict(health, lock_held=True))
                    with self.assertRaises(ValueError):
                        run(args)
                    self.assertIn("--read-only", call.call_args.args[0])
                    (store / ".send.sock").touch()
                    with self.assertRaises(ValueError):
                        run(args)
                    (store / ".send.sock").unlink()
                    call.side_effect = [doc, subprocess.CompletedProcess([], 1, b""), doc]
                    self.assertEqual(run(args)["status"], "uncertain")
                    with self.assertRaises(FileExistsError):
                        run(args)
                self.assertEqual(sum("send" in c.args[0] for c in call.call_args_list), 1)

    def test_direct_receipt_requires_complete_matching_metadata(self):
        import json
        from wand_send_csv import direct_receipt
        to = "15550001001@s.whatsapp.net"
        file = {"name": "a.csv", "mime_type": "text/csv", "media": "document", "ptt": "false"}
        base = {"sent": True, "id": "SERIAL123", "to": to, "file": file}
        def receipt(body):
            return direct_receipt(json.dumps({"success": True, "data": body}), to, "a.csv")
        self.assertEqual(receipt(base), {"status": "accepted", "message_id": "SERIAL123"})
        self.assertEqual(receipt(dict(base, store_warning="private")), {
            "status": "accepted", "message_id": "SERIAL123", "local_history_warning": True})
        for value in (None, [], dict(base, id=None), dict(base, to="15550001002@s.whatsapp.net"),
                      dict(base, sent=1), dict(base, store_warning=None),
                      dict(base, file=dict(file, name="b.csv")), dict(base, file=dict(file, media="image")),
                      dict(base, file=dict(file, mime_type="text/plain")), dict(base, file=None)):
            with self.subTest(value=value), self.assertRaises(ValueError):
                receipt(value)
        with self.assertRaises(ValueError):
            direct_receipt('{"success":true,"success":false,"data":{}}', to, "a.csv")

    def test_transport_environment_fail_closed(self):
        from wand_send_csv import transport_env
        store = Path("/synthetic/store")
        env = {"WACLI_STORE_DIR": str(store), "WACLI_MEDIA_ROOTS": "/synthetic"}
        self.assertEqual(transport_env(store, env), env)
        for key, val in {"WACLI_READONLY": "1", "WACLI_STORE_DIR": "/other",
                         "WACLI_ACCOUNT": "another", "WACLI_CONFIG": "/other",
                         "WACLI_NEW_FLAG": ""}.items():
            with self.subTest(key=key), self.assertRaises(ValueError):
                transport_env(store, {**env, key: val})
