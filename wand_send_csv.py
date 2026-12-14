"""Operator-only, opt-in delivery of an explicitly approved CSV to a pinned DM."""
import argparse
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agent_config import load_config, load_scope

MAX_CSV = 1024 * 1024
MARKERS = ("PAUSED-FOR-RESTART", "RECEIVER-SUPERVISOR-HALTED.json")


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


def authorization(to, data, name, caption):
    payload = ["wand-private-csv-v1", to, hashlib.sha256(data).hexdigest(),
               name, hashlib.sha256(caption.encode()).hexdigest()]
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()


def gate(store):
    private(store.lstat(), is_dir=True)
    for name in MARKERS:
        try:
            (store / name).lstat()
        except FileNotFoundError:
            continue
        raise ValueError("Receiver pause or halt is active.")


def run(args):
    config = Path(args.config)
    if not config.is_absolute() or any(not p.is_absolute() for p in (args.file, args.caption_file)):
        raise ValueError("Use absolute paths.")
    read_private(config, 64 * 1024)
    settings = load_config(config)
    read_private(settings.allowlist, MAX_CSV)
    if not valid_dm(args.to) or args.to not in {x["jid"] for x in load_scope(settings)}:
        raise ValueError("Destination is not an approved personal DM.")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,70}\.csv", args.filename):
        raise ValueError("Unsafe CSV filename.")
    data = read_private(args.file, MAX_CSV)
    if not data or b"\0" in data or "\n" not in data.decode("utf-8"):
        raise ValueError("Expected a nonempty UTF-8 CSV.")
    caption = read_private(args.caption_file, 1000).decode("utf-8").strip()
    if not caption or "\0" in caption:
        raise ValueError("Invalid caption.")
    digest = authorization(args.to, data, args.filename, caption)
    if args.command == "plan":
        return {"status": "dry_run", "approval": digest}
    if os.environ.get("WAND_ENABLE_PRIVATE_CSV_SEND") != "1" or not args.approve or not hmac.compare_digest(args.approve, digest):
        raise ValueError("Explicit opt-in and matching approval are required.")
    if os.environ.get("WACLI_READONLY"):
        raise ValueError("The inherited wacli read-only policy is active.")
    gate(settings.store)
    journal = settings.monitoring_dir
    private(journal.lstat(), is_dir=True)
    env = os.environ.copy()
    prefix = [settings.wacli, "--store", str(settings.store), "--json", "--timeout", "25s"]
    check = subprocess.run(prefix + ["--read-only", "doctor"], capture_output=True, env=env,
                           stdin=subprocess.DEVNULL, timeout=30, check=True)
    health = json.loads(check.stdout)["data"]
    if (health.get("authenticated") is not True or health.get("lock_held") is not False
            or health.get("session_revoked") or health.get("lock_owner_pid")):
        raise ValueError("Authenticated unlocked store required.")
    gate(settings.store)
    fd = os.open(journal / ("wand-csv-" + digest + ".intent"), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("reserved; do not automatically retry\n")
        f.flush()
        os.fsync(f.fileno())
    with tempfile.TemporaryDirectory(prefix="wand-csv-", dir=journal) as scratch:
        payload = Path(scratch) / args.filename
        with os.fdopen(os.open(payload, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
            f.write(data)
        gate(settings.store)
        try:
            result = subprocess.run(prefix + ["--lock-wait", "0s", "send", "file",
                                    "--as", "document", "--mime", "text/csv",
                                    "--to", args.to, "--filename", args.filename,
                                    "--file", str(payload), "--caption", caption],
                                    capture_output=True, env=env, stdin=subprocess.DEVNULL, timeout=30)
            evidence = json.loads(result.stdout)
            response = evidence.get("data") or {}
            message_id = response.get("message_id") or response.get("id")
            if not result.returncode and evidence.get("success") is True and response.get("sent") is True and response.get("to") == args.to and isinstance(message_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{8,128}", message_id):
                return {"status": "accepted", "message_id": message_id}
        except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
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
    p.add_argument("--approve")
    args = p.parse_args()
    try:
        result = run(args)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
        result = {"status": "blocked", "action": "Verify private inputs, authorization, singleton handoff and intent; never retry an uncertain send."}
    print(json.dumps(result))
    return 0 if result["status"] in {"dry_run", "accepted"} else 2


if __name__ == "__main__":
    sys.exit(main())
