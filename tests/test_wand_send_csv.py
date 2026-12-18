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
        import time
        from unittest.mock import patch
        from wand_send_csv import SENDER_VERSION, authorization, intent_id, run, store_identity
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = root / "store"
            store.mkdir(mode=0o700)
            (store / "session.db").touch(mode=0o600)
            monitor = store / "monitor"
            monitor.mkdir(mode=0o700)
            to = "15550001001@s.whatsapp.net"
            lid = "17770000005@lid"
            sender = root / "strict"
            sender.write_bytes(b"synthetic strict executable")
            sender.chmod(0o700)
            checksum = hashlib.sha256(sender.read_bytes()).hexdigest()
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
                                      filename="tasks.csv", caption_file=caption, approval_file=None, lid=lid, sender=sender, sender_sha256=checksum)
            with patch("wand_send_csv.subprocess.run") as call:
                with patch.object(args, "sender_sha256", "a" * 64):
                    with self.assertRaises(ValueError):
                        run(args)
                    call.assert_not_called()
                digest = run(args)["approval"]
                approval = root / "approval.json"
                approval.write_text(json.dumps({"version": 2, "to": to, "lid": lid, "store": str(store.resolve()),
                                                "digest": digest, "expires_at": int(time.time()) + 600}))
                approval.chmod(0o600)
                args.approval_file = approval
                call.assert_not_called()
                args.command = "send"
                with patch.dict(os.environ, {"WAND_ENABLE_PRIVATE_CSV_SEND": "0"}):
                    with self.assertRaises(ValueError):
                        run(args)
                call.assert_not_called()
                with patch.dict(os.environ, {"WAND_ENABLE_PRIVATE_CSV_SEND": "1"}):
                    args.approval_file = None
                    with self.assertRaises(ValueError):
                        run(args)
                    call.assert_not_called()
                    args.approval_file = approval
                    health = {"authenticated": True, "lock_held": False, "session_revoked": False,
                              "connected": False, "store_dir": str(store)}
                    def report(payload):
                        return subprocess.CompletedProcess([], 0, json.dumps(
                            {"success": True, "data": payload}).encode())
                    doc = report(health)
                    version = subprocess.CompletedProcess([], 0, SENDER_VERSION, b"")
                    call.return_value = subprocess.CompletedProcess([], 0, b"wacli 0.20.0\n", b"")
                    with self.assertRaises(ValueError):
                        run(args)
                    args.command = "identity"
                    call.side_effect = [version, report({"to": to, "lid": lid, "source": "local-cache"})]
                    self.assertEqual(run(args)["lid"], lid)
                    self.assertIn("--read-only", call.call_args.args[0])
                    args.command = "send"
                    call.side_effect = [version, report(dict(health, lock_held=True))]
                    with self.assertRaises(ValueError):
                        run(args)
                    self.assertIn("--read-only", call.call_args.args[0])
                    call.side_effect = [version]
                    (store / ".send.sock").touch()
                    with self.assertRaises(ValueError):
                        run(args)
                    (store / ".send.sock").unlink()
                    call.side_effect = [version, doc, subprocess.CompletedProcess([], 1, b"private"), version, doc]
                    self.assertEqual(run(args)["status"], "uncertain")
                    intent = next(monitor.glob("*.intent"))
                    terminal = next(monitor.glob("*.terminal"))
                    self.assertEqual(json.loads(intent.read_text())["status"], "reserved")
                    self.assertEqual(json.loads(terminal.read_text()), {"status": "uncertain"})
                    self.assertEqual(terminal.stat().st_mode & 0o777, 0o600)
                    with self.assertRaises(FileExistsError):
                        run(args)
                    caption.write_text("Changed but same CSV")
                    args.command = "plan"
                    manifest = json.loads(approval.read_text())
                    manifest["digest"] = run(args)["approval"]
                    approval.write_text(json.dumps(manifest))
                    args.command = "send"
                    call.side_effect = [version, doc]
                    with self.assertRaises(FileExistsError):
                        run(args)
                sends = [c.args[0] for c in call.call_args_list if "send" in c.args[0]]
                self.assertEqual(len(sends), 1)
                self.assertIn("--wand-strict-csv", sends[0])
                self.assertEqual(sends[0][sends[0].index("--wand-approved-lid") + 1], lid)
                # A distinct synthetic payload gets a fresh independent manifest:
                args.command = "plan"
                csv.write_text("Task\nDistinct\n")
                manifest = json.loads(approval.read_text())
                manifest["digest"] = run(args)["approval"]
                approval.write_text(json.dumps(manifest))
                args.command = "send"
                receipt = {"sent": True, "id": "EXACT1234", "to": to, "lid": lid,
                           "file": {"name": "tasks.csv", "mime_type": "text/csv", "media": "document",
                                    "ptt": "false"}}
                call.side_effect = [version, doc, report(receipt)]
                with patch.dict(os.environ, {"WAND_ENABLE_PRIVATE_CSV_SEND": "1"}):
                    self.assertEqual(run(args), {"status": "accepted", "message_id": "EXACT1234"})
                preflight = root / "preflight.json"
                preflight.write_text(json.dumps({"version": 1, "operation": "recipient-preflight",
                                                "to": to, "lid": lid, "store": str(store.resolve()),
                                                "sender_sha256": checksum, "expires_at": int(time.time()) + 600}))
                preflight.chmod(0o600)
                args.command = "preflight"
                args.file = args.filename = args.caption_file = None
                args.approval_file = preflight
                before = set(monitor.iterdir())
                call.side_effect = [version, report({"evidence": "wand-csv-phase-v1", "operation": "preflight",
                                                      "phase": "verified_no_upload", "to": to, "lid": lid})]
                with patch.dict(os.environ, {"WAND_ENABLE_CSV_RECIPIENT_PREFLIGHT": "1"}):
                    self.assertEqual(run(args), {"status": "preflight_verified"})
                invocation = call.call_args.args[0]
                self.assertIn("wand-csv-preflight", invocation)
                self.assertTrue({"--file", "--caption", "send"}.isdisjoint(invocation))
                self.assertEqual(set(monitor.iterdir()), before)
                args.command = "plan"
                args.file, args.filename, args.caption_file = csv, "tasks.csv", caption
                csv.write_text("Task\nLegacy\n")
                previous_sender = "8" * 64
                old_approval = authorization(to, csv.read_bytes(), args.filename, caption.read_text(),
                                             store_identity(store), lid, previous_sender)
                migration = "wand-csv-" + intent_id(to, csv.read_bytes())
                first = monitor / (migration + ".intent")
                old_record = b"reserved; do not automatically retry\n"
                first.write_bytes(old_record)
                first.chmod(0o600)
                marker = store / ".last-send-at"
                marker.write_text("2025-01-01T12:00:00Z\n")
                marker.chmod(0o600)
                os.utime(marker, (1735732800, 1735732800))
                manifest = json.loads(approval.read_text())
                manifest["digest"] = run(args)["approval"]
                approval.write_text(json.dumps(manifest))
                recovery = root / "recovery.json"
                recovery.write_text(json.dumps({
                    "version": 1, "operation": "single-csv-recovery", "to": to, "lid": lid,
                    "store": str(store.resolve()), "digest": manifest["digest"], "expires_at": int(time.time()) + 600,
                    "previous_intent_sha256": hashlib.sha256(first.read_bytes()).hexdigest(),
                    "proof": {"kind": "legacy-before-upload", "legacy_release": "0.20.0-wand-strict-csv.1",
                              "marker_sha256": hashlib.sha256(marker.read_bytes()).hexdigest(),
                              "marker_mtime_ns": marker.stat().st_mtime_ns, "previous_terminated": True,
                              "singleton_verified": True, "no_matching_receipt": True, "independent_review": True,
                              "previous_sender_sha256": previous_sender, "previous_approval_digest": old_approval},
                }))
                recovery.chmod(0o600)
                args.command, args.approval_file, args.recovery_file = "send", approval, recovery
                call.side_effect = [version, doc, report(receipt), version, doc]
                with patch.dict(os.environ, {"WAND_ENABLE_PRIVATE_CSV_SEND": "1",
                                             "WAND_ENABLE_CSV_SINGLE_RECOVERY": "1"}):
                    self.assertEqual(run(args)["status"], "accepted")
                    with self.assertRaises(FileExistsError):
                        run(args)
                self.assertEqual(first.read_bytes(), old_record)
                retry = json.loads((monitor / (migration + ".retry.intent")).read_text())
                self.assertEqual(retry["original"], first.name)
                self.assertFalse((monitor / (migration + ".terminal")).exists())
                self.assertEqual(json.loads((monitor / (migration + ".retry.terminal")).read_text())["status"],
                                 "accepted")


    def test_direct_receipt_requires_complete_matching_metadata(self):
        import json
        from wand_send_csv import direct_receipt
        to = "15550001001@s.whatsapp.net"
        file = {"name": "a.csv", "mime_type": "text/csv", "media": "document", "ptt": "false"}
        lid = "17770000005@lid"
        base = {"sent": True, "id": "SERIAL123", "to": to, "lid": lid, "file": file}
        def receipt(body):
            return direct_receipt(json.dumps({"success": True, "data": body}), to, lid, "a.csv")
        self.assertEqual(receipt(base), {"status": "accepted", "message_id": "SERIAL123"})
        self.assertEqual(receipt(dict(base, store_warning="private")), {
            "status": "accepted", "message_id": "SERIAL123", "local_history_warning": True})
        for value in (None, [], dict(base, id=None), dict(base, to="15550001002@s.whatsapp.net"),
                      dict(base, sent=1), dict(base, lid="17770000006@lid"), dict(base, store_warning=None),
                      dict(base, file=dict(file, name="b.csv")), dict(base, file=dict(file, media="image")),
                      dict(base, file=dict(file, mime_type="text/plain")), dict(base, file=None)):
            with self.subTest(value=value), self.assertRaises(ValueError):
                receipt(value)
        with self.assertRaises(ValueError):
            direct_receipt('{"success":true,"success":false,"data":{}}', to, lid, "a.csv")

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

    def test_csv_formula_guard_and_strict_shape(self):
        from wand_send_csv import validate_csv
        validate_csv("Name,Task\nজয়া,'=Safe text\n".encode())
        for raw in ("Name,Task\nX,\ufeff\t=1\n", "Name,Task\nX,\u200b +1\n", "Name,Task\nX,-1\n",
                    "Name,Task\nX,@fn\n", 'Name,Task\nX,"unterminated\n', "A,B\nC\n"):
            import csv
            with self.subTest(raw=raw), self.assertRaises((ValueError, csv.Error)):
                validate_csv(raw.encode())

    def test_approval_requires_separate_exact_expiring_manifest(self):
        from wand_send_csv import validate_approval
        import json
        to = "15550001001@s.whatsapp.net"
        store = Path("/synthetic/store")
        lid = "17770000005@lid"
        record = {"version": 2, "to": to, "lid": lid, "store": str(store), "digest": "a" * 64, "expires_at": 1010}
        validate_approval(json.dumps(record), to, lid, store, "a" * 64, now=1000)
        for edit in ({"expires_at": 1000}, {"expires_at": 9999}, {"expires_at": True},
                     {"store": "/other"}, {"lid": "17770000006@lid"}, {"to": "15550001002@s.whatsapp.net"}, {"digest": "b" * 64}):
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                validate_approval(json.dumps({**record, **edit}), to, lid, store, "a" * 64, now=1000)

    def test_only_exact_preupload_phase_from_failed_candidate_is_trusted(self):
        import json
        import subprocess
        from wand_send_csv import phase_evidence
        evidence = {"evidence": "wand-csv-phase-v1", "operation": "send",
                    "phase": "not_uploaded", "code": "directory_unavailable"}
        def receipt(rc, data):
            return subprocess.CompletedProcess([], rc, json.dumps(
                {"success": True, "data": data, "error": None}), b"private raw error")
        self.assertEqual(phase_evidence(receipt(1, evidence), "send"), "directory_unavailable")
        for rc, body in ((0, evidence), (-9, evidence), (1, dict(evidence, operation="preflight")),
                         (1, dict(evidence, phase="upload_started")), (1, dict(evidence, x="private")),
                         (1, dict(evidence, code="raw argument"))):
            with self.subTest(rc=rc, body=body):
                self.assertIsNone(phase_evidence(receipt(rc, body), "send"))

    def test_preflight_consent_has_no_file_or_send_permission(self):
        import json
        from wand_send_csv import validate_preflight_approval
        to, lid, checksum = "15550001001@s.whatsapp.net", "17770000005@lid", "a" * 64
        store = Path("/private/synthetic")
        record = {"version": 1, "operation": "recipient-preflight", "to": to, "lid": lid,
                  "store": str(store), "sender_sha256": checksum, "expires_at": 1010}
        validate_preflight_approval(json.dumps(record), to, lid, store, checksum, now=1000)
        for edit in ({"expires_at":1000}, {"operation":"send"}, {"sender_sha256":"b" * 64},
                     {"to":"15550001002@s.whatsapp.net"}, {"digest":"a" * 64}):
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                validate_preflight_approval(json.dumps({**record, **edit}), to, lid, store, checksum, now=1000)

    def test_single_recovery_requires_original_and_deterministic_proof(self):
        import hashlib
        import json
        import time
        from wand_send_csv import validate_recovery
        with tempfile.TemporaryDirectory() as temp:
            store = Path(temp)
            first = store / "original.intent"
            term = store / "original.terminal"
            marker = store / ".last-send-at"
            first.write_bytes(b"reserved; do not automatically retry\n")
            marker.write_bytes(b"2025-01-01T12:00:00.123456789Z\n")
            import os
            os.utime(marker, (1735732800, 1735732800))
            for f in (first, marker):
                f.chmod(0o600)
            digest = lambda f: hashlib.sha256(f.read_bytes()).hexdigest()
            to, lid, now, approval = "15550001001@s.whatsapp.net", "17770000005@lid", int(time.time()), "1" * 64
            common = {"version": 1, "operation": "single-csv-recovery", "to": to,
                      "lid": lid, "store": str(store), "digest": approval, "expires_at": now + 600,
                      "previous_intent_sha256": digest(first)}
            legacy = {"kind": "legacy-before-upload", "legacy_release": "0.20.0-wand-strict-csv.1",
                      "marker_before_sha256": digest(marker), "marker_after_sha256": digest(marker),
                      "previous_sender_sha256": "2" * 64, "previous_approval_digest":"3" * 64,
                      "previous_terminated": True, "singleton_verified": True,
                      "no_matching_receipt": True, "independent_review": True}
            def check(review):
                return validate_recovery(json.dumps({**common, "proof":review}), to, lid, store,
                                         approval, first, term, now=now, logical="4" * 64,
                                         legacy_digest=lambda prior_sender: "3" * 64)
            self.assertEqual(check(legacy)["kind"], "legacy-before-upload")
            for mutation in ({"marker_after_sha256": "f" * 64}, {"no_matching_receipt":False},
                             {"independent_review":False}, {"legacy_release":"0.20.0"}, {"previous_approval_digest":"5" * 64}):
                with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                    check({**legacy, **mutation})
            persisted = {k: v for k, v in legacy.items() if not k.startswith("marker_")}
            persisted.update(marker_sha256=digest(marker), marker_mtime_ns=marker.stat().st_mtime_ns)
            self.assertEqual(check(persisted)["kind"], "legacy-before-upload")
            with self.assertRaises(ValueError):
                check({**persisted, "marker_mtime_ns": 0})
            first.write_text(json.dumps({"status":"reserved","logical_sha256":"4" * 64}) + "\n")
            common["previous_intent_sha256"] = digest(first)
            term.write_text('{"status":"uncertain"}\n')
            term.chmod(0o600)
            with self.assertRaises(ValueError):
                check(legacy)
            with self.assertRaises(ValueError):
                check({"kind":"structured-before-upload", "terminal_sha256":digest(term)})
            term.write_text('{"status":"not_uploaded","code":"directory_unavailable","evidence":"strict-child-v1"}\n')
            self.assertEqual(check({"kind":"structured-before-upload",
                                    "terminal_sha256":digest(term)})["kind"], "structured-before-upload")
            term.write_text('{"status":"not_uploaded","code":"local_gate_failed"}\n')
            with self.assertRaises(ValueError):
                check({"kind":"structured-before-upload", "terminal_sha256":digest(term)})

    def test_isoformat_fraction_parsing(self):
        from datetime import datetime, timedelta, timezone
        from wand_send_csv import parse_isoformat
        utc = timezone.utc
        cases = (
            ("2025-01-01T12:00:00Z", datetime(2025, 1, 1, 12, tzinfo=utc)),
            ("2025-01-01T12:00:00.1Z", datetime(2025, 1, 1, 12, 0, 0, 100000, tzinfo=utc)),
            ("2025-01-01T12:00:00.12+00:00", datetime(2025, 1, 1, 12, 0, 0, 120000, tzinfo=utc)),
            ("2025-01-01T12:00:00.123+05:30",
             datetime(2025, 1, 1, 12, tzinfo=timezone(timedelta(hours=5, minutes=30))).replace(microsecond=123000)),
            ("2025-01-01T12:00:00.123456789+00:00", datetime(2025, 1, 1, 12, 0, 0, 123456, tzinfo=utc)),
            ("2025-01-01T12:00:00.123456789Z", datetime(2025, 1, 1, 12, 0, 0, 123456, tzinfo=utc)),
            ("2025-01-01T12:00:00+00:00", datetime(2025, 1, 1, 12, tzinfo=utc)),
            ("2025-01-01T12:00:00", datetime(2025, 1, 1, 12)),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(parse_isoformat(text), expected)
        for text in ("not-a-date", "2025-01-01T12:00:00.123456789+00:00junk"):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    parse_isoformat(text)
