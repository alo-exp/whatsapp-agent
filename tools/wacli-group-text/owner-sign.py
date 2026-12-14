"""Run only on the owner's independent signing device, never inside MCP."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import tempfile
import sys
import time
import unicodedata

HEX64 = re.compile(r"[0-9a-f]{64}")
PHONE = re.compile(r"[1-9][0-9]{7,14}@s\.whatsapp\.net")
GROUP = re.compile(r"[0-9]{8,22}(?:-[0-9]{5,14})?@g\.us")
MEMBERSHIP = re.compile(r"[A-Za-z0-9+/=_:.-]{1,160}")
SPKI_ED25519 = bytes.fromhex("302a300506032b6570032100")
LOCATOR_KEYS = {"account", "store", "scope_sha256", "group_jid", "group_name"}


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Ambiguous owner input.")
    return result


def read_private(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o077):
            raise ValueError("Input must be a private owner-only regular file.")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Owner input exceeds its size limit.")
    return data


def clean_visible(text, *, multiline=False):
    return bool(text.strip()) and all(c == "\n" and multiline or unicodedata.category(c) not in
                                      {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in text)


def prepared_consent(review, policy, message, *, no_preview, terminal, now, id_factory=secrets.token_hex):
    expected_review = LOCATOR_KEYS | {"status", "participant_version_id", "authority_sha256", "allow_no_preview"}
    expected_policy = LOCATOR_KEYS | {"operator_public_key"}
    if (not isinstance(review, dict) or set(review) != expected_review
            or not isinstance(policy, dict) or not expected_policy <= policy.keys()
            or policy.keys() - expected_policy - {"allow_no_preview"}
            or review["status"] != "verified" or type(review["allow_no_preview"]) is not bool
            or type(policy.get("allow_no_preview", False)) is not bool
            or any(not isinstance(review[k], str) or review[k] != policy[k] for k in LOCATOR_KEYS)
            or not PHONE.fullmatch(review["account"]) or not GROUP.fullmatch(review["group_jid"])
            or not Path(review["store"]).is_absolute() or not clean_visible(review["store"])
            or not clean_visible(review["group_name"]) or not HEX64.fullmatch(review["scope_sha256"])
            or not isinstance(review["authority_sha256"], str) or not HEX64.fullmatch(review["authority_sha256"])
            or not isinstance(policy["operator_public_key"], str) or not HEX64.fullmatch(policy["operator_public_key"])
            or not isinstance(review["participant_version_id"], str)
            or not MEMBERSHIP.fullmatch(review["participant_version_id"])):
        raise ValueError("Receiver review does not match the pinned owner signer policy.")
    if no_preview and not (policy.get("allow_no_preview") is True and review["allow_no_preview"] is True):
        raise ValueError("No-preview sending is not independently enabled in both owner policies.")
    text = message.decode("utf-8")
    if not clean_visible(text, multiline=True) or len(message) > 4000:
        raise ValueError("Use visible exact UTF-8 text with LF line breaks and no control or bidi formatting.")
    message_sha = hashlib.sha256(message).hexdigest()
    operation = id_factory(16)
    if not re.fullmatch(r"[a-f0-9]{32}", operation):
        raise ValueError("Invalid approval identity.")
    challenge = id_factory(4).upper()
    expires = now + 600
    terminal.write("\nOne WhatsApp action: send one plain-text group message.\n")
    terminal.write(f"Linked account: {review['account']}\nExact group: {review['group_name']}\n")
    terminal.write(f"Group JID: {review['group_jid']}\nMembership version: {review['participant_version_id']}\n")
    terminal.write(f"Payload: {len(message)} UTF-8 bytes; SHA-256 {message_sha}\n")
    terminal.write(f"Approval ID: {operation}; expires {datetime.fromtimestamp(expires, timezone.utc).isoformat()}\n")
    if no_preview:
        terminal.write("\nWARNING: The message body is deliberately NOT displayed. You are authorizing the exact prepared bytes identified above.\n")
        answer = f"SEND WITHOUT PREVIEW {challenge}"
    else:
        terminal.write("\n----- START EXACT DRAFT -----\n")
        terminal.write(text)
        terminal.write("\n----- END EXACT DRAFT (display separators are not sent) -----\n")
        terminal.write("Final LF is present.\n" if text.endswith("\n") else "Final LF is absent.\n")
        answer = f"SEND {challenge}"
    terminal.write(f"Type {answer} to approve this one action, or press Enter to cancel: ")
    terminal.flush()
    if terminal.readline(128).rstrip("\n") != answer:
        raise ValueError("No exact action-time owner approval was entered.")
    return {**{key: review[key] for key in LOCATOR_KEYS}, "version": 1,
            "operation": "wand-owner-group-text-v1", "approval_id": operation,
            "authority_sha256": review["authority_sha256"],
            "participant_version_id": review["participant_version_id"], "text_sha256": message_sha,
            "consent_mode": "no_preview" if no_preview else "full_preview", "expires_at": expires}


def save_once(directory, name, contents):
    if not Path(directory).is_absolute():
        raise ValueError("The owner outbox must be absolute.")
    dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(dfd)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("The owner outbox must be private.")
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
        with os.fdopen(fd, "wb") as stream:
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        os.fsync(dfd)
    finally:
        os.close(dfd)


class OwnerTerminal:
    def __init__(self, reader, writer):
        self.reader = reader
        self.writer = writer

    def write(self, text):
        return self.writer.write(text)

    def flush(self):
        self.writer.flush()

    def readline(self, limit):
        return self.reader.readline(limit)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ("review-file", "signer-policy", "text-file", "private-key", "owner-outbox", "openssl"):
        p.add_argument("--" + arg, type=Path, required=True)
    p.add_argument("--no-preview", action="store_true")
    args = p.parse_args()
    try:
        if not args.openssl.is_absolute() or not args.private_key.is_absolute():
            raise ValueError("OpenSSL and key paths must be absolute and owner-trusted.")
        # Check the key as a private local input but do not return or display its bytes.
        read_private(args.private_key, 16384)
        review_result = json.loads(read_private(args.review_file, 4096), object_pairs_hook=unique)
        if not isinstance(review_result, dict) or review_result.get("success") is not True:
            raise ValueError("A successful guarded group inspection is required.")
        policy = json.loads(read_private(args.signer_policy, 4096), object_pairs_hook=unique)
        text = read_private(args.text_file, 4000)
        terminal_fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY | os.O_CLOEXEC)
        try:
            if not os.isatty(terminal_fd):
                raise ValueError("An independent interactive owner terminal is required.")
            with os.fdopen(os.dup(terminal_fd), "r", encoding="utf-8", newline="") as reader, \
                 os.fdopen(os.dup(terminal_fd), "w", buffering=1, encoding="utf-8", newline="") as writer:
                record = prepared_consent(review_result["data"], policy, text, no_preview=args.no_preview,
                                          terminal=OwnerTerminal(reader, writer), now=int(time.time()))
        finally:
            os.close(terminal_fd)
        key = str(args.private_key)
        pub = subprocess.run([str(args.openssl), "pkey", "-in", key, "-pubout", "-outform", "DER"],
                             check=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=15).stdout
        if len(pub) != 44 or pub[:12] != SPKI_ED25519 or pub[12:].hex() != policy["operator_public_key"]:
            raise ValueError("The independent signer key differs from the pinned public key.")
        if time.time() >= record["expires_at"]:
            raise ValueError("The manual approval expired before signing.")
        raw = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        # OpenSSL 3's one-shot Ed25519 CLI needs a named, seekable input.
        # Its temporary consent copy lives in a separate owner-only directory.
        with tempfile.TemporaryDirectory(prefix="wand-owner-consent-") as temporary:
            unsigned = Path(temporary) / "consent.json"
            with os.fdopen(os.open(unsigned, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                   0o600), "wb") as stream:
                stream.write(raw)
            signature = subprocess.run([str(args.openssl), "pkeyutl", "-sign", "-rawin", "-inkey", key,
                                        "-in", str(unsigned)], stdin=subprocess.DEVNULL,
                                       check=True, capture_output=True, timeout=15).stdout
        if len(signature) != 64:
            raise ValueError("The signer did not return a raw Ed25519 signature.")
        save_once(args.owner_outbox, record["approval_id"] + ".json", raw)
        save_once(args.owner_outbox, record["approval_id"] + ".sig", signature)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        if type(exc) is ValueError:
            print(str(exc), file=sys.stderr)
        else:
            print("Independent approval was not completed.", file=sys.stderr)
        return 2
    print(record["approval_id"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
