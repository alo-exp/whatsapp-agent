"""Operator-only, opt-in delivery of an explicitly approved CSV to a pinned DM."""
import argparse
import csv
import io
from datetime import datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agent_config import parse_config, parse_scope
from guarded_journal import open_journal
from guarded_receiver_config import validated_policy

MAX_CSV = 1024 * 1024
MAX_APPROVAL_SECONDS = 20 * 60
SENDER_VERSION = b"wacli 0.20.0-wand-strict-csv.4\n"
MARKERS = ("PAUSED-FOR-RESTART", "RECEIVER-SUPERVISOR-HALTED.json", ".send.sock")
POLICY_ENV = {"WACLI_MEDIA_ROOTS", "WACLI_SYNC_MAX_MESSAGES", "WACLI_SYNC_MAX_DB_SIZE"}


def valid_dm(jid):
    return re.fullmatch(r"[1-9][0-9]{7,14}@s\.whatsapp\.net", jid) is not None


def valid_lid(jid):
    return isinstance(jid, str) and re.fullmatch(r"[1-9][0-9]{0,19}@lid", jid) is not None


def sender_fingerprint(path, expected):
    if not path.is_absolute() or not re.fullmatch(r"[a-f0-9]{64}", expected):
        raise ValueError("An absolute pinned strict sender is required.")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as binary:
        info = os.fstat(binary.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o022 or not info.st_mode & 0o100 or info.st_nlink != 1
                or not 0 < info.st_size <= 128 * 1024 * 1024):
            raise ValueError("Unsafe strict sender executable.")
        digest = hashlib.sha256()
        while block := binary.read(1024 * 1024):
            digest.update(block)
    if not hmac.compare_digest(digest.hexdigest(), expected):
        raise ValueError("Strict sender checksum differs.")
    return digest.hexdigest()


def require_sender_version(binary, env):
    result = subprocess.run([binary, "--version"], capture_output=True, env=env,
                            stdin=subprocess.DEVNULL, timeout=5, check=True)
    if result.stdout != SENDER_VERSION or result.stderr:
        raise ValueError("Strict sender version is not supported.")


def private(info, is_dir=False):
    valid = stat.S_ISDIR if is_dir else stat.S_ISREG
    if (not valid(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or (not is_dir and info.st_nlink != 1)):
        raise ValueError("Unsafe private path.")


def read_private_snapshot(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        private(info)
        data = f.read(limit + 1)
        after = os.fstat(f.fileno())
        if (info.st_mtime_ns, info.st_size) != (after.st_mtime_ns, after.st_size):
            raise ValueError("Private file changed while being read.")
    if len(data) > limit:
        raise ValueError("Input exceeds size limit.")
    return data, info


def read_private(path, limit):
    return read_private_snapshot(path, limit)[0]


def authorization(to, data, name, caption, store=None, lid=None, sender_digest=None):
    payload = ["wand-private-csv-v3", str(store), to, lid, sender_digest, hashlib.sha256(data).hexdigest(),
               name, hashlib.sha256(caption.encode()).hexdigest()]
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()


def intent_id(to, data):
    # A recompiled sender or a different caption must not silently replay this CSV.
    return hashlib.sha256(b"wand-private-csv-intent-v1\0" + to.encode() + b"\0" + data).hexdigest()


def transport_env(store, inherited, *, allow_readonly=False):
    """Retain known policy restrictions, reject unexpected transport selectors."""
    for key, value in inherited.items():
        if key.startswith(("DYLD_", "LD_")):
            raise ValueError("Unexpected dynamic loader environment.")
        if not key.startswith("WACLI_") or key in POLICY_ENV:
            continue
        if key == "WACLI_READONLY" and allow_readonly:
            continue
        if key == "WACLI_STORE_DIR" and value == str(store):
            continue
        raise ValueError("Unexpected or conflicting wacli environment.")
    return inherited.copy()


def unique_keys(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate keys in transport response.")
    return data


def success_data(stdout):
    receipt = json.loads(stdout, object_pairs_hook=unique_keys)
    if (not isinstance(receipt, dict) or receipt.get("success") is not True
            or not isinstance(receipt.get("data"), dict) or receipt.get("error") is not None):
        raise ValueError("Unverified transport response.")
    return receipt["data"]


def direct_receipt(stdout, to, lid, filename):
    data = success_data(stdout)
    expected_file = {"name": filename, "mime_type": "text/csv",
                     "media": "document", "ptt": "false"}
    message_id = data.get("id")
    if (data.get("sent") is not True or data.get("to") != to or data.get("lid") != lid or data.get("file") != expected_file
            or not isinstance(message_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", message_id)):
        raise ValueError("Unverified document receipt.")
    result = {"status": "accepted", "message_id": message_id}
    if "store_warning" in data:
        if not isinstance(data["store_warning"], str) or not data["store_warning"].strip():
            raise ValueError("Malformed local history warning.")
        result["local_history_warning"] = True
    return result


def validate_approval(raw, to, lid, store, digest, *, now):
    record = json.loads(raw, object_pairs_hook=unique_keys)
    if (not isinstance(record, dict) or set(record) != {"version", "to", "lid", "store", "digest", "expires_at"}
            or type(record["version"]) is not int or record["version"] != 2
            or record["to"] != to or record["lid"] != lid or record["store"] != str(store)
            or not isinstance(record["digest"], str) or not re.fullmatch(r"[a-f0-9]{64}", record["digest"])
            or not hmac.compare_digest(record["digest"], digest)
            or type(record["expires_at"]) is not int or not (now < record["expires_at"] <= now + MAX_APPROVAL_SECONDS)):
        raise ValueError("Missing or invalid one-time approval.")


def validate_csv(data):
    if not data or b"\0" in data or b"\n" not in data:
        raise ValueError("Expected a nonempty UTF-8 CSV.")
    rows = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    width = 0
    for number, row in enumerate(rows, start=1):
        if number == 1:
            width = len(row)
        if not 1 <= width <= 64 or len(row) != width or number > 10001:
            raise ValueError("Unexpected CSV dimensions.")
        for field in row:
            if len(field) > 8192:
                raise ValueError("CSV field exceeds size limit.")
            for char in field:
                if char.isspace() or unicodedata.category(char) in {"Cc", "Cf"}:
                    continue
                if char in "=+-@":
                    raise ValueError("CSV contains a spreadsheet formula prefix.")
                break
    if not width or number < 2:
        raise ValueError("CSV must contain a header and data.")


def store_identity(store):
    info = store.lstat()
    private(info, is_dir=True)
    paired = (store / "session.db").lstat()
    if (not stat.S_ISREG(paired.st_mode) or paired.st_uid != os.getuid()
            or paired.st_mode & 0o022 or paired.st_nlink != 1):
        raise ValueError("Unsafe paired session file.")
    return (str(store.resolve()), info.st_dev, info.st_ino, paired.st_dev, paired.st_ino)


CHILD_PHASE_CODES = {
    "invalid_arguments", "store_busy", "store_open_failed", "not_authenticated",
    "self_recipient", "cached_mapping_mismatch", "connect_failed", "registration_unavailable",
    "registration_mismatch", "directory_unavailable", "directory_mismatch",
    "reverse_mapping_mismatch", "identity_unverified", "send_guard_failed",
    "connect_canceled", "connect_login_timeout", "connect_socket_timeout", "connect_dns_failed",
    "connect_tls_trust", "connect_noise_failed", "connect_network_failed", "connect_websocket_failed",
    "connect_session_revoked", "connect_client_outdated", "connect_account_restricted",
    "connect_stream_replaced", "connect_token_refresh_failed", "connect_reconnect_required",
    "connect_login_rejected", "connect_session_marker_failed", "connect_login_unclassified",
    "connect_session_unavailable", "connect_websocket_timeout", "connect_noise_timeout",
}


def phase_evidence(process, operation):
    if process.returncode != 1:
        return None
    try:
        data = success_data(process.stdout)
        if (set(data) == {"evidence", "operation", "phase", "code"}
                and data["evidence"] == "wand-csv-phase-v1" and data["operation"] == operation
                and data["phase"] == "not_uploaded" and data["code"] in CHILD_PHASE_CODES):
            return data["code"]
    except (ValueError, TypeError, RecursionError):
        pass
    return None


def require_private_approval(path, switch):
    if os.environ.get(switch) != "1" or path is None or not path.is_absolute():
        raise ValueError("Explicit opt-in and a private approval file are required.")
    if Path(__file__).resolve().parent in path.resolve().parents:
        raise ValueError("Approval file must be outside the source directory.")
    return read_private(path, 4096)


def validate_preflight_approval(raw, to, lid, store, checksum, *, now):
    data = json.loads(raw, object_pairs_hook=unique_keys)
    keys = {"version", "operation", "to", "lid", "store", "sender_sha256", "expires_at"}
    if (not isinstance(data, dict) or set(data) != keys or type(data["version"]) is not int
            or data["version"] != 1 or data["operation"] != "recipient-preflight"
            or data["to"] != to or data["lid"] != lid or data["store"] != str(store)
            or data["sender_sha256"] != checksum or type(data["expires_at"]) is not int
            or not (now < data["expires_at"] <= now + MAX_APPROVAL_SECONDS)):
        raise ValueError("Invalid recipient preflight approval.")


def verified_preflight(args, settings, identity, sender_digest, prefix, env):
    if not valid_lid(args.lid) or any(value is not None for value in (args.file, args.filename, args.caption_file)):
        raise ValueError("Recipient preflight does not take a file or caption.")
    approval = require_private_approval(args.approval_file, "WAND_ENABLE_CSV_RECIPIENT_PREFLIGHT")
    require_sender_version(str(args.sender), env)
    gate(settings.store)
    if store_identity(settings.store) != identity:
        raise ValueError("The store changed during handoff.")
    validate_preflight_approval(
        approval, args.to, args.lid, Path(identity[0]), sender_digest, now=time.time())
    try:
        result = subprocess.run(prefix + ["--lock-wait", "0s", "wand-csv-preflight",
                                          "--to", args.to, "--wand-approved-lid", args.lid],
                                capture_output=True, env=env, stdin=subprocess.DEVNULL, timeout=70)
        if result.returncode == 0:
            expected = {"evidence": "wand-csv-phase-v1", "operation": "preflight",
                        "phase": "verified_no_upload", "to": args.to, "lid": args.lid}
            if success_data(result.stdout) == expected:
                return {"status": "preflight_verified"}
        if code := phase_evidence(result, "preflight"):
            return {"status": "preflight_blocked", "code": code}
    except (OSError, ValueError, TypeError, RecursionError, subprocess.SubprocessError):
        pass
    return {"status": "preflight_unverified"}


def parse_isoformat(text):
    # Python 3.9 fromisoformat only accepts 3- or 6-digit fractions and no
    # 'Z'; normalise the fraction to 6 digits (truncating, never rounding)
    # and expand a trailing 'Z' so 3.11+ behaviour is preserved.
    match = re.fullmatch(r"(.*T\d{2}:\d{2}(?::\d{2})?)(?:\.(\d+))?(.*)", text, re.DOTALL)
    if match is None:
        raise ValueError("Invalid isoformat string: {!r}".format(text))
    head, fraction, tail = match.groups()
    if fraction is None:
        normalised = head + tail
    else:
        normalised = head + "." + (fraction + "000000")[:6] + tail
    if normalised.endswith("Z"):
        normalised = normalised[:-1] + "+00:00"
    return datetime.fromisoformat(normalised)


def file_digest(data):
    return hashlib.sha256(data).hexdigest()


def validate_recovery(raw, to, lid, store, digest, original, terminal, *, now, logical, legacy_digest):
    keys = {"version", "operation", "to", "lid", "store", "digest", "expires_at",
            "previous_intent_sha256", "proof"}
    approval = json.loads(raw, object_pairs_hook=unique_keys)
    if (not isinstance(approval, dict) or set(approval) != keys
            or type(approval["version"]) is not int or approval["version"] != 1
            or approval["operation"] != "single-csv-recovery" or approval["to"] != to
            or approval["lid"] != lid or approval["store"] != str(store) or approval["digest"] != digest
            or type(approval["expires_at"]) is not int or not (now < approval["expires_at"] <= now + MAX_APPROVAL_SECONDS)):
        raise ValueError("Invalid recovery approval.")
    old, old_stat = read_private_snapshot(original, 4096)
    old_digest = file_digest(old)
    proof = approval["proof"]
    if approval["previous_intent_sha256"] != old_digest or not isinstance(proof, dict):
        raise ValueError("Missing or mismatched original intent.")
    kind = proof.get("kind")
    link = {"kind": kind, "previous_intent_sha256": old_digest,
            "recovery_approval_sha256": file_digest(raw.encode() if isinstance(raw, str) else raw)}
    if kind == "structured-before-upload":
        if (set(proof) != {"kind", "terminal_sha256"}
                or json.loads(old, object_pairs_hook=unique_keys) != {"status": "reserved", "logical_sha256": logical}):
            raise ValueError("Invalid structured recovery evidence.")
        evidence = read_private(terminal, 4096)
        phase = json.loads(evidence, object_pairs_hook=unique_keys)
        if (proof["terminal_sha256"] != file_digest(evidence) or not isinstance(phase, dict)
                or set(phase) != {"status", "code", "evidence"} or phase["status"] != "not_uploaded"
                or phase["evidence"] != "strict-child-v1"
                or phase["code"] not in CHILD_PHASE_CODES):
            raise ValueError("No authenticated pre-upload terminal evidence.")
        link["previous_terminal_sha256"] = file_digest(evidence)
    elif kind == "legacy-before-upload":
        base = {"kind", "legacy_release", "previous_terminated", "singleton_verified",
                "no_matching_receipt", "independent_review", "previous_sender_sha256",
                "previous_approval_digest"}
        observed = {"marker_before_sha256", "marker_after_sha256"}
        metadata = {"marker_sha256", "marker_mtime_ns"}
        proof_keys = set(proof) - base
        if (proof_keys not in (observed, metadata) or not base <= proof.keys()
                or proof["legacy_release"] != "0.20.0-wand-strict-csv.1"
                or not all(proof[key] is True for key in ("previous_terminated", "singleton_verified",
                                                        "no_matching_receipt", "independent_review"))
                or old != b"reserved; do not automatically retry\n" or os.path.lexists(terminal)):
            raise ValueError("Legacy evidence cannot support recovery.")
        old_sender = proof["previous_sender_sha256"]
        if (not isinstance(old_sender, str) or not re.fullmatch(r"[a-f0-9]{64}", old_sender)
                or proof["previous_approval_digest"] != legacy_digest(old_sender)):
            raise ValueError("Legacy original payload and route do not match the recovered approval.")
        link["legacy_previous_approval_digest"] = proof["previous_approval_digest"]
        marker, mark_stat = read_private_snapshot(store / ".last-send-at", 256)
        marker_digest = file_digest(marker)
        timestamp = parse_isoformat(marker.decode("ascii").strip())
        if (timestamp.utcoffset() is None or timestamp.timestamp() >= old_stat.st_mtime
                or mark_stat.st_mtime_ns >= old_stat.st_mtime_ns):
            raise ValueError("The previous upload boundary cannot be ruled out.")
        if proof_keys == observed:
            consistent = marker_digest == proof["marker_before_sha256"] == proof["marker_after_sha256"]
        else:
            consistent = (type(proof["marker_mtime_ns"]) is int and mark_stat.st_mtime_ns == proof["marker_mtime_ns"]
                          and marker_digest == proof["marker_sha256"])
        if not consistent:
            raise ValueError("Corroborating marker evidence differs.")
        link["legacy_marker_sha256"] = marker_digest
        link["legacy_marker_mtime_ns"] = mark_stat.st_mtime_ns
    else:
        raise ValueError("Unknown or ambiguous recovery evidence.")
    return link


def gate(store):
    private(store.lstat(), is_dir=True)
    for name in MARKERS:
        try:
            (store / name).lstat()
        except FileNotFoundError:
            continue
        raise ValueError("Receiver pause, halt or send socket is active.")


def run(args):
    config = Path(args.config)
    if not config.is_absolute():
        raise ValueError("Use absolute paths.")
    if getattr(args, "recovery_file", None) is not None and args.command != "send":
        raise ValueError("Recovery approval is accepted only for an explicit send invocation.")
    settings = parse_config(read_private(config, 64 * 1024))
    scope = parse_scope(settings, read_private(settings.allowlist, MAX_CSV))
    if not valid_dm(args.to) or args.to not in {x["jid"] for x in scope}:
        raise ValueError("Destination is not an approved personal DM.")
    if args.sender.resolve() == Path(settings.wacli).resolve():
        raise ValueError("The strict sender must not be the receiver executable.")
    sender_digest = sender_fingerprint(args.sender, args.sender_sha256)
    binary = str(args.sender)
    env = transport_env(settings.store, os.environ, allow_readonly=args.command in {"identity", "plan"})
    prefix = [binary, "--store", str(settings.store), "--json", "--timeout", "65s"]
    identity = store_identity(settings.store)
    if args.command == "identity":
        require_sender_version(binary, env)
        result = subprocess.run(prefix + ["--read-only", "wand-csv-identity", "--to", args.to],
                                capture_output=True, env=env, stdin=subprocess.DEVNULL, timeout=30, check=True)
        identity = success_data(result.stdout)
        if identity.get("to") != args.to or identity.get("source") != "local-cache" or not valid_lid(identity.get("lid")):
            raise ValueError("Local cached identity is unavailable or unverified.")
        return {"status": "local_identity", "to": args.to, "lid": identity["lid"]}
    if args.command == "preflight":
        return verified_preflight(args, settings, identity, sender_digest, prefix, env)
    if not valid_lid(args.lid) or any(p is None or not p.is_absolute() for p in (args.file, args.caption_file)):
        raise ValueError("Use absolute paths and the independently approved exact LID.")
    if not isinstance(args.filename, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,70}\.csv", args.filename):
        raise ValueError("Unsafe CSV filename.")
    data = read_private(args.file, MAX_CSV)
    validate_csv(data)
    caption = read_private(args.caption_file, 1000).decode("utf-8")
    if not caption.strip() or "\0" in caption:
        raise ValueError("Invalid caption.")
    canonical_store = Path(identity[0])
    digest = authorization(args.to, data, args.filename, caption, identity, args.lid, sender_digest)
    logical = authorization(args.to, data, args.filename, caption, identity, args.lid)
    if args.command == "plan":
        return {"status": "dry_run", "approval": digest}
    approval = require_private_approval(args.approval_file, "WAND_ENABLE_PRIVATE_CSV_SEND")
    validate_approval(approval, args.to, args.lid, canonical_store, digest, now=time.time())
    require_sender_version(binary, env)
    gate(settings.store)
    with open_journal(settings.monitoring_dir) as journal:
        if settings.guarded_csv_receiver is not None:
            validated_policy(settings, journal)
        return send_with_journal(args, settings, identity, approval, canonical_store, digest, logical, prefix, env, journal, data, caption)


def direct_journal_gate(journal):
    if not journal.is_current():
        raise ValueError("Direct transport journal changed.")
    for endpoint in (".wand-csv.sock", ".wand-group-v4.sock"):
        try:
            os.stat(endpoint, dir_fd=journal.fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        raise ValueError("The guarded receiver endpoint is active or needs reconciliation.")


def send_with_journal(args, settings, identity, approval, canonical_store, digest, logical, prefix, env, journal, data, caption):
    direct_journal_gate(journal)
    check = subprocess.run(prefix + ["--read-only", "doctor"], capture_output=True, env=env,
                           stdin=subprocess.DEVNULL, timeout=30, check=True)
    health = success_data(check.stdout)
    if (health.get("authenticated") is not True or health.get("lock_held") is not False
            or health.get("session_revoked") is not False or health.get("lock_owner_pid")
            or health.get("connected") is not False or health.get("store_error")
            or not isinstance(health.get("store_dir"), str)
            or Path(health["store_dir"]).resolve() != settings.store.resolve()):
        raise ValueError("Authenticated unlocked store required.")
    gate(settings.store)
    direct_journal_gate(journal)
    attempt = "wand-csv-" + intent_id(args.to, data)
    original = journal.path / (attempt + ".intent")
    recovery_file = getattr(args, "recovery_file", None)
    if recovery_file is None:
        journal.create(original.name, {"status": "reserved", "logical_sha256": logical})
    else:
        recovery = require_private_approval(recovery_file, "WAND_ENABLE_CSV_SINGLE_RECOVERY")
        def legacy_digest(sender):
            return authorization(args.to, data, args.filename, caption, identity, args.lid, sender)
        linkage = validate_recovery(recovery, args.to, args.lid, canonical_store, digest,
                                    original, journal.path / (attempt + ".terminal"), now=time.time(),
                                    logical=logical, legacy_digest=legacy_digest)
        attempt += ".retry"
        journal.create(attempt + ".intent", {"status": "reserved", "original": original.name,
                                                         "logical_sha256": logical, "evidence": linkage})
    result = attempt_once(args, settings, identity, approval, canonical_store, digest, prefix, env, journal, data, caption)
    terminal = {"status": result["status"]}
    if "code" in result:
        terminal["code"] = result["code"]
    if result.get("code") in CHILD_PHASE_CODES:
        terminal["evidence"] = "strict-child-v1"
    try:
        journal.create(attempt + ".terminal", terminal)
    except (OSError, ValueError):
        result["terminal_journal_warning"] = True
    return result


def attempt_once(args, settings, identity, approval, canonical_store, digest, prefix, env, journal, data, caption):
    invoked = False
    try:
        with tempfile.TemporaryDirectory(prefix="wand-csv-", dir=journal.path) as scratch:
            payload = Path(scratch) / args.filename
            with os.fdopen(os.open(payload, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
                f.write(data)
            gate(settings.store)
            direct_journal_gate(journal)
            if store_identity(settings.store) != identity:
                raise ValueError("The store changed during handoff.")
            sender_fingerprint(args.sender, args.sender_sha256)
            validate_approval(approval, args.to, args.lid, canonical_store, digest, now=time.time())
            invoked = True
            result = subprocess.run(prefix + ["--lock-wait", "0s", "send", "file",
                                    "--wand-strict-csv", "--wand-approved-lid", args.lid,
                                    "--as", "document", "--mime", "text/csv",
                                    "--to", args.to, "--filename", args.filename,
                                    "--file", str(payload), "--caption", caption],
                                    capture_output=True, env=env, stdin=subprocess.DEVNULL, timeout=70)
            if result.returncode == 0:
                return direct_receipt(result.stdout, args.to, args.lid, args.filename)
            if code := phase_evidence(result, "send"):
                return {"status": "not_uploaded", "code": code}
    except (OSError, ValueError, TypeError, RecursionError, subprocess.SubprocessError):
        if not invoked:
            return {"status": "not_uploaded", "code": "local_gate_failed"}
    return {"status": "uncertain", "action": "Verify delivery before any new approval. Do not retry automatically."}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=("identity", "preflight", "plan", "send"))
    p.add_argument("--config", required=True, type=Path)
    p.add_argument("--to", required=True)
    p.add_argument("--sender", type=Path, required=True)
    p.add_argument("--sender-sha256", required=True)
    p.add_argument("--lid")
    p.add_argument("--file", type=Path)
    p.add_argument("--filename")
    p.add_argument("--caption-file", type=Path)
    p.add_argument("--approval-file", type=Path)
    p.add_argument("--recovery-file", type=Path)
    args = p.parse_args()
    try:
        result = run(args)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, csv.Error, subprocess.SubprocessError):
        result = {"status": "blocked", "action": "Verify private inputs, authorization, singleton handoff and intent; never retry an uncertain send."}
    print(json.dumps(result))
    return 0 if result["status"] in {"local_identity", "preflight_verified", "dry_run", "accepted"} else 2


if __name__ == "__main__":
    sys.exit(main())
