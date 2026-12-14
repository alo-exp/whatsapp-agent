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
MARKERS = ("PAUSED-FOR-RESTART", "RECEIVER-SUPERVISOR-HALTED.json", ".send.sock")
POLICY_ENV = {"WACLI_MEDIA_ROOTS", "WACLI_SYNC_MAX_MESSAGES", "WACLI_SYNC_MAX_DB_SIZE"}


def valid_dm(jid):
    return re.fullmatch(r"[1-9][0-9]{7,14}@s\.whatsapp\.net", jid) is not None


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


def authorization(to, data, name, caption, store=None):
    payload = ["wand-private-csv-v2", str(store), to, hashlib.sha256(data).hexdigest(),
               name, hashlib.sha256(caption.encode()).hexdigest()]
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()


def transport_env(store, inherited):
    """Retain known policy restrictions, reject unexpected transport selectors."""
    for key, value in inherited.items():
        if not key.startswith("WACLI_") or key in POLICY_ENV:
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


def direct_receipt(stdout, to, filename):
    data = success_data(stdout)
    expected_file = {"name": filename, "mime_type": "text/csv",
                     "media": "document", "ptt": "false"}
    message_id = data.get("id")
    if (data.get("sent") is not True or data.get("to") != to or data.get("file") != expected_file
            or not isinstance(message_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", message_id)):
        raise ValueError("Unverified document receipt.")
    result = {"status": "accepted", "message_id": message_id}
    if "store_warning" in data:
        if not isinstance(data["store_warning"], str) or not data["store_warning"].strip():
            raise ValueError("Malformed local history warning.")
        result["local_history_warning"] = True
    return result


def validate_approval(raw, to, store, digest, *, now):
    record = json.loads(raw, object_pairs_hook=unique_keys)
    if (not isinstance(record, dict) or set(record) != {"version", "to", "store", "digest", "expires_at"}
            or type(record["version"]) is not int or record["version"] != 1
            or record["to"] != to or record["store"] != str(store)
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
    return (str(store.resolve()), info.st_dev, info.st_ino)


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
    if not config.is_absolute() or any(not p.is_absolute() for p in (args.file, args.caption_file)):
        raise ValueError("Use absolute paths.")
    settings = parse_config(read_private(config, 64 * 1024))
    scope = parse_scope(settings, read_private(settings.allowlist, MAX_CSV))
    if not valid_dm(args.to) or args.to not in {x["jid"] for x in scope}:
        raise ValueError("Destination is not an approved personal DM.")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,70}\.csv", args.filename):
        raise ValueError("Unsafe CSV filename.")
    data = read_private(args.file, MAX_CSV)
    validate_csv(data)
    caption = read_private(args.caption_file, 1000).decode("utf-8")
    if not caption.strip() or "\0" in caption:
        raise ValueError("Invalid caption.")
    identity = store_identity(settings.store)
    canonical_store = Path(identity[0])
    digest = authorization(args.to, data, args.filename, caption, identity)
    if args.command == "plan":
        return {"status": "dry_run", "approval": digest}
    if os.environ.get("WAND_ENABLE_PRIVATE_CSV_SEND") != "1" or args.approval_file is None or not args.approval_file.is_absolute():
        raise ValueError("Explicit opt-in and a private approval file are required.")
    if Path(__file__).resolve().parent in args.approval_file.resolve().parents:
        raise ValueError("Approval file must be outside the source directory.")
    approval = read_private(args.approval_file, 4096)
    validate_approval(approval, args.to, canonical_store, digest, now=time.time())
    env = transport_env(settings.store, os.environ)
    gate(settings.store)
    journal = settings.monitoring_dir
    private(journal.lstat(), is_dir=True)
    prefix = [settings.wacli, "--store", str(settings.store), "--json", "--timeout", "25s"]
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
    fd = os.open(journal / ("wand-csv-" + digest + ".intent"), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("reserved; do not automatically retry\n")
        f.flush()
        os.fsync(f.fileno())
    directory = os.open(journal, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    with tempfile.TemporaryDirectory(prefix="wand-csv-", dir=journal) as scratch:
        payload = Path(scratch) / args.filename
        with os.fdopen(os.open(payload, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
            f.write(data)
        gate(settings.store)
        if store_identity(settings.store) != identity:
            raise ValueError("The store changed during handoff.")
        validate_approval(approval, args.to, canonical_store, digest, now=time.time())
        try:
            result = subprocess.run(prefix + ["--lock-wait", "0s", "send", "file",
                                    "--as", "document", "--mime", "text/csv",
                                    "--to", args.to, "--filename", args.filename,
                                    "--file", str(payload), "--caption", caption],
                                    capture_output=True, env=env, stdin=subprocess.DEVNULL, timeout=30)
            if not result.returncode:
                return direct_receipt(result.stdout, args.to, args.filename)
        except (OSError, ValueError, AttributeError, RecursionError, subprocess.SubprocessError):
            pass
    return {"status": "uncertain", "action": "Verify delivery before any new approval. Do not retry automatically."}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=("plan", "send"))
    p.add_argument("--config", required=True, type=Path)
    p.add_argument("--to", required=True)
    p.add_argument("--file", type=Path, required=True)
    p.add_argument("--filename", required=True)
    p.add_argument("--caption-file", type=Path, required=True)
    p.add_argument("--approval-file", type=Path)
    args = p.parse_args()
    try:
        result = run(args)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, csv.Error, subprocess.SubprocessError):
        result = {"status": "blocked", "action": "Verify private inputs, authorization, singleton handoff and intent; never retry an uncertain send."}
    print(json.dumps(result))
    return 0 if result["status"] in {"dry_run", "accepted"} else 2


if __name__ == "__main__":
    sys.exit(main())
