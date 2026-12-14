"""Prevalidated handoff for a single guarded receiver, never generic fallback."""
from contextlib import contextmanager
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import unicodedata

from agent_config import parse_scope
from guarded_journal import open_journal

TEXT_VERSION = b"wacli 0.20.0-wand-group-text.4\n"
CSV_VERSIONS = {b"wacli 0.20.0-wand-guarded-csv.2\n", b"wacli 0.20.0-wand-guarded-csv.3\n"}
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


def group_key(name):
    return unicodedata.normalize("NFKC", name).casefold().strip()


def parse_group_policy(policy, scope_sha256, entries):
    if (not isinstance(policy, dict) or not {"scope_sha256", "groups"} <= policy.keys()
            or policy.keys() - {"scope_sha256", "groups", "allow_no_preview"}
            or type(policy.get("allow_no_preview", False)) is not bool
            or policy["scope_sha256"] != scope_sha256 or not isinstance(policy["groups"], list)
            or not 1 <= len(policy["groups"]) <= 32):
        raise ValueError("Invalid guarded group policy.")
    groups, normalized, seen_jids = {}, set(), set()
    for group in policy["groups"]:
        if not isinstance(group, dict) or set(group) != {"jid", "name"}:
            raise ValueError("Invalid guarded group.")
        jid, name = group["jid"], group["name"]
        if (not isinstance(jid, str) or not re.fullmatch(r"[0-9]{8,22}(?:-[0-9]{5,14})?@g\.us", jid)
                or not isinstance(name, str) or not 1 <= len(name.encode()) <= 160
                or not group_key(name) or any(unicodedata.category(c) in {"Cc", "Cf"} for c in name)
                or group_key(name) in normalized or jid in seen_jids):
            raise ValueError("Guarded group titles or identities are ambiguous.")
        matches = [entry for entry in entries if entry["jid"].endswith("@g.us")
                   and group_key(entry["name"]) == group_key(name)]
        if len(matches) != 1 or matches[0]["jid"] != jid or matches[0]["name"] != name:
            raise ValueError("Guarded group title or identity is outside the uniquely pinned scope.")
        groups[name] = jid
        normalized.add(group_key(name))
        seen_jids.add(jid)
    return groups


def validated_policy(settings, journal):
    guard = settings.guarded_csv_receiver
    if guard is None or not journal.is_current():
        raise ValueError("No guarded receiver policy or current journal.")
    raw = private_read(guard.policy_file, 4096)
    if hashlib.sha256(raw).hexdigest() != guard.policy_sha256:
        raise ValueError("Guarded receiver policy changed.")
    policy = json.loads(raw, object_pairs_hook=unique_keys)
    keys = {"operator_public_key", "journal_directory", "journal_device", "journal_inode", "account", "to"}
    if (not isinstance(policy, dict) or not keys <= policy.keys() or policy.keys() - keys - {"group_text"}
            or policy["journal_directory"] != str(journal.path)
            or type(policy["journal_device"]) is not int or type(policy["journal_inode"]) is not int
            or (policy["journal_device"], policy["journal_inode"]) != journal.identity
            or not isinstance(policy["operator_public_key"], str) or not re.fullmatch(r"[a-f0-9]{64}", policy["operator_public_key"])
            or not isinstance(policy["account"], str) or not re.fullmatch(PHONE, policy["account"])
            or not isinstance(policy["to"], str) or (policy["to"] and not re.fullmatch(PHONE, policy["to"]))
            or policy["account"] == policy["to"]):
        raise ValueError("Guarded receiver policy does not match the pinned journal and personal scope.")
    scope = parse_scope(settings, private_read(settings.allowlist, 1024 * 1024))
    if policy["to"] and policy["to"] not in {entry["jid"] for entry in scope}:
        raise ValueError("Guarded receiver recipient is outside the pinned scope.")
    if ("group_text" in policy) != (guard.text_approval_inbox is not None) or (
            not policy["to"] and not guard.text_approval_inbox):
        raise ValueError("Group text must explicitly opt in with a private owner approval inbox and scope.")
    if guard.text_approval_inbox is not None:
        if policy["to"]:
            raise ValueError("Combined guarded CSV and group text are not supported.")
        parse_group_policy(policy["group_text"], settings.allowlist_sha256, scope)
    return raw


def authority_material(settings):
    """Capture the exact current owner-controlled authority generation."""
    guard = settings.guarded_csv_receiver
    if guard is None or settings.config_source is None or not settings.config_sha256:
        raise ValueError("A canonical managed settings file is required for guarded authority.")
    inputs = (
        ("config", settings.config_source, settings.config_sha256, 64 * 1024),
        ("policy", guard.policy_file, guard.policy_sha256, 4096),
        ("allowlist", settings.allowlist, settings.allowlist_sha256, 1024 * 1024),
    )
    records = []
    for kind, lexical, expected, maximum in inputs:
        canonical = lexical.resolve(strict=True)
        initial = lexical.lstat()
        if not stat.S_ISREG(initial.st_mode) or initial.st_uid != os.getuid() or initial.st_mode & 0o077:
            raise ValueError("Unsafe canonical authority input.")
        fd = os.open(canonical, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            raw = stream.read(maximum + 1)
            after = os.fstat(stream.fileno())
        end = lexical.lstat()
        def fingerprint(s):
            return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_mode, s.st_nlink, s.st_uid)
        if (any(fingerprint(info) != fingerprint(initial) for info in (before, after, end))
                or lexical.resolve(strict=True) != canonical or before.st_nlink != 1
                or not 0 < len(raw) <= maximum or len(raw) != before.st_size
                or hashlib.sha256(raw).hexdigest() != expected):
            raise ValueError("Canonical authority input changed.")
        # A lexical alias is not a durable authority path. A whole-canonical
        # file name must be monitored, or removing an alias could leave a live grant.
        if lexical != canonical:
            raise ValueError("Configure canonical authority paths without aliases.")
        records.append(dict(kind=kind, path=str(canonical), sha256=expected,
                            device=before.st_dev, inode=before.st_ino, size=before.st_size,
                            mtime_ns=before.st_mtime_ns, ctime_ns=before.st_ctime_ns))
    if len({record["path"] for record in records}) != 3:
        raise ValueError("Guarded authority requires three distinct files.")
    return json.dumps({"version": 1, "files": records}, ensure_ascii=False,
                      sort_keys=True, separators=(",", ":")).encode("utf-8")


def guarded_receiver_args(policy_fd, journal_fd, monitoring, authority_fd=None):
    args = ("--wand-guarded-csv-policy-fd", str(policy_fd),
            "--wand-guarded-csv-journal-fd", str(journal_fd),
            "--wand-guarded-csv-monitoring-dir", str(monitoring))
    if authority_fd is not None:
        args += ("--wand-guarded-authority-fd", str(authority_fd))
    return args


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
    if any(key.startswith(("DYLD_", "LD_")) for key in env):
        raise ValueError("Guarded receiver cannot use this inherited policy/environment.")
    with open_journal(settings.monitoring_dir) as journal:
        raw = validated_policy(settings, journal)
        if env.get("WACLI_MEDIA_ROOTS") and json.loads(raw)["to"]:
            raise ValueError("Guarded CSV cannot prove the inherited media-root policy.")
        if receiver_hash(settings.wacli) != guard.receiver_sha256:
            raise ValueError("Guarded receiver executable checksum differs.")
        version = probe([settings.wacli, "--version"], env=env, capture_output=True,
                        stdin=subprocess.DEVNULL, timeout=5, check=True)
        text_mode = guard.text_approval_inbox is not None
        versions = {TEXT_VERSION} if text_mode else CSV_VERSIONS
        if (version.stdout not in versions or version.stderr or version.returncode != 0
                or not journal.is_current()):
            raise ValueError("Guarded receiver executable or journal is unsupported.")
        if not text_mode:
            # Prior guarded CSV has no group capability or live authority
            # descriptor. Preserve its exact validated launch protocol.
            with tempfile.TemporaryFile(mode="w+b", dir=journal.path) as legacy_policy:
                legacy_policy.write(raw)
                legacy_policy.flush()
                legacy_policy.seek(0)
                if receiver_hash(settings.wacli) != guard.receiver_sha256 or not journal.is_current():
                    raise ValueError("Guarded CSV executable or journal changed before launch.")
                yield (guarded_receiver_args(legacy_policy.fileno(), journal.fd, journal.path),
                       (legacy_policy.fileno(), journal.fd))
            return
        authority = authority_material(settings)
        with tempfile.TemporaryFile(mode="w+b", dir=journal.path) as policy, \
             tempfile.TemporaryFile(mode="w+b", dir=journal.path) as proof:
            policy.write(raw)
            policy.flush()
            policy.seek(0)
            proof.write(authority)
            proof.flush()
            proof.seek(0)
            if (receiver_hash(settings.wacli) != guard.receiver_sha256 or not journal.is_current()
                    or authority != authority_material(settings)):
                raise ValueError("Guarded receiver executable, journal or authority changed before launch.")
            yield (guarded_receiver_args(policy.fileno(), journal.fd, journal.path, proof.fileno()),
                   (policy.fileno(), journal.fd, proof.fileno()))
