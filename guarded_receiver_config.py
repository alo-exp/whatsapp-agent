"""Prevalidated handoff for a single guarded receiver, never generic fallback."""
from contextlib import contextmanager
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile

from agent_config import parse_scope
from guarded_journal import open_journal

VERSION = b"wacli 0.20.0-wand-guarded-csv.2\n"
PHONE = r"[1-9][0-9]{7,14}@s\.whatsapp\.net"


def unique_keys(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("Ambiguous guarded receiver policy.")
    return record


def private_read(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o077):
            raise ValueError("Unsafe guarded receiver input.")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Guarded receiver input is oversized.")
    return data


def validated_policy(settings, journal):
    guard = settings.guarded_csv_receiver
    if guard is None or not journal.is_current():
        raise ValueError("No guarded receiver policy or current journal.")
    raw = private_read(guard.policy_file, 4096)
    if hashlib.sha256(raw).hexdigest() != guard.policy_sha256:
        raise ValueError("Guarded receiver policy changed.")
    policy = json.loads(raw, object_pairs_hook=unique_keys)
    keys = {"operator_public_key", "journal_directory", "journal_device", "journal_inode", "account", "to"}
    if (not isinstance(policy, dict) or set(policy) != keys
            or policy["journal_directory"] != str(journal.path)
            or type(policy["journal_device"]) is not int or type(policy["journal_inode"]) is not int
            or (policy["journal_device"], policy["journal_inode"]) != journal.identity
            or not isinstance(policy["operator_public_key"], str) or not re.fullmatch(r"[a-f0-9]{64}", policy["operator_public_key"])
            or not isinstance(policy["account"], str) or not re.fullmatch(PHONE, policy["account"])
            or not isinstance(policy["to"], str) or not re.fullmatch(PHONE, policy["to"])
            or policy["account"] == policy["to"]):
        raise ValueError("Guarded receiver policy does not match the pinned journal and personal scope.")
    scope = parse_scope(settings, private_read(settings.allowlist, 1024 * 1024))
    if policy["to"] not in {entry["jid"] for entry in scope}:
        raise ValueError("Guarded receiver recipient is outside the pinned scope.")
    return raw


def guarded_receiver_args(policy_fd, journal_fd, monitoring):
    return ("--wand-guarded-csv-policy-fd", str(policy_fd),
            "--wand-guarded-csv-journal-fd", str(journal_fd),
            "--wand-guarded-csv-monitoring-dir", str(monitoring))


def receiver_hash(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or info.st_mode & 0o022 or not info.st_mode & 0o100 or not 0 < info.st_size <= 128 * 1024 * 1024):
            raise ValueError("Unsafe guarded receiver executable.")
        digest = hashlib.sha256()
        while block := stream.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


@contextmanager
def guarded_launch(settings, env, *, probe=subprocess.run):
    guard = settings.guarded_csv_receiver
    if guard is None:
        yield (), ()
        return
    if env.get("WACLI_MEDIA_ROOTS") or any(key.startswith(("DYLD_", "LD_")) for key in env):
        raise ValueError("Guarded receiver cannot use this inherited policy/environment.")
    with open_journal(settings.monitoring_dir) as journal:
        raw = validated_policy(settings, journal)
        if receiver_hash(settings.wacli) != guard.receiver_sha256:
            raise ValueError("Guarded receiver executable checksum differs.")
        version = probe([settings.wacli, "--version"], env=env, capture_output=True,
                        stdin=subprocess.DEVNULL, timeout=5, check=True)
        if version.stdout != VERSION or version.stderr or not journal.is_current():
            raise ValueError("Guarded receiver executable or journal is unsupported.")
        with tempfile.TemporaryFile(mode="w+b", dir=journal.path) as policy:
            policy.write(raw)
            policy.flush()
            policy.seek(0)
            if receiver_hash(settings.wacli) != guard.receiver_sha256 or not journal.is_current():
                raise ValueError("Guarded receiver executable or journal changed before launch.")
            yield guarded_receiver_args(policy.fileno(), journal.fd, journal.path), (policy.fileno(), journal.fd)
