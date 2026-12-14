"""Operator-only, opt-in delivery of an explicitly approved CSV to a pinned DM."""
import argparse
import csv
import io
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

MAX_CSV = 1024 * 1024
MAX_APPROVAL_SECONDS = 20 * 60
SENDER_VERSION = b"wacli 0.20.0-wand-strict-csv.2\n"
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


def read_private(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        private(os.fstat(f.fileno()))
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Input exceeds size limit.")
    return data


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
                                capture_output=True, env=env, stdin=subprocess.DEVNULL, timeout=30)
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


def durable_create(path, record):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(record, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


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
    settings = parse_config(read_private(config, 64 * 1024))
    scope = parse_scope(settings, read_private(settings.allowlist, MAX_CSV))
    if not valid_dm(args.to) or args.to not in {x["jid"] for x in scope}:
        raise ValueError("Destination is not an approved personal DM.")
    if args.sender.resolve() == Path(settings.wacli).resolve():
        raise ValueError("The strict sender must not be the receiver executable.")
    sender_digest = sender_fingerprint(args.sender, args.sender_sha256)
    binary = str(args.sender)
    env = transport_env(settings.store, os.environ, allow_readonly=args.command in {"identity", "plan"})
    prefix = [binary, "--store", str(settings.store), "--json", "--timeout", "25s"]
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
    if args.command == "plan":
        return {"status": "dry_run", "approval": digest}
    approval = require_private_approval(args.approval_file, "WAND_ENABLE_PRIVATE_CSV_SEND")
    validate_approval(approval, args.to, args.lid, canonical_store, digest, now=time.time())
    require_sender_version(binary, env)
    gate(settings.store)
    journal = settings.monitoring_dir
    private(journal.lstat(), is_dir=True)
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
    attempt = "wand-csv-" + intent_id(args.to, data)
    durable_create(journal / (attempt + ".intent"), {"status": "reserved"})
    result = attempt_once(args, settings, identity, approval, canonical_store, digest, prefix, env, journal, data, caption)
    terminal = {"status": result["status"]}
    if "code" in result:
        terminal["code"] = result["code"]
    try:
        durable_create(journal / (attempt + ".terminal"), terminal)
    except OSError:
        result["terminal_journal_warning"] = True
    return result


def attempt_once(args, settings, identity, approval, canonical_store, digest, prefix, env, journal, data, caption):
    invoked = False
    try:
        with tempfile.TemporaryDirectory(prefix="wand-csv-", dir=journal) as scratch:
            payload = Path(scratch) / args.filename
            with os.fdopen(os.open(payload, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
                f.write(data)
            gate(settings.store)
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
                                    capture_output=True, env=env, stdin=subprocess.DEVNULL, timeout=30)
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
    args = p.parse_args()
    try:
        result = run(args)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, csv.Error, subprocess.SubprocessError):
        result = {"status": "blocked", "action": "Verify private inputs, authorization, singleton handoff and intent; never retry an uncertain send."}
    print(json.dumps(result))
    return 0 if result["status"] in {"local_identity", "preflight_verified", "dry_run", "accepted"} else 2


if __name__ == "__main__":
    sys.exit(main())
