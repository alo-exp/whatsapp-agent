"""Explicit owner-signed group text, forwarded only to the local guarded receiver."""
import hashlib
import json
import os
import re
import socket
import stat
import time

from agent_config import load_config, parse_scope
from guarded_journal import open_journal
from guarded_receiver_config import authority_material, parse_group_policy, private_read, unique_keys, validated_policy

MAX_TEXT = 4000
APPROVAL_ID = re.compile(r"[a-f0-9]{32}")
MESSAGE_ID = re.compile(r"[A-Za-z0-9_-]{8,128}")
TOOL = {
    "name": "send_group_text",
    "description": "Submit one exact group message independently signed by the owner. The approval ID comes from the owner, never a tool or confirmation boolean. No preview fetch, retry, or background send. Accepted means the WhatsApp server acknowledged it, not recipient delivery or read.",
    "inputSchema": {"type": "object", "additionalProperties": False,
                    "properties": {"approval_id": {"type": "string", "pattern": "^[a-f0-9]{32}$"},
                                   "group_name": {"type": "string", "maxLength": 160},
                                   "text": {"type": "string", "maxLength": MAX_TEXT}},
                    "required": ["approval_id", "group_name", "text"]},
    "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True},
}
STATUS_TOOL = {
    "name": "group_text_status",
    "description": "Read the local result for one owner approval ID without sending or retrying. Accepted is server acknowledgement, not recipient delivery or read.",
    "inputSchema": {"type": "object", "additionalProperties": False,
                    "properties": {"approval_id": {"type": "string", "pattern": "^[a-f0-9]{32}$"}},
                    "required": ["approval_id"]},
    "annotations": {"readOnlyHint": True, "openWorldHint": False},
}


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def load_enabled():
    settings = load_config()
    guard = settings.guarded_csv_receiver
    if guard is None or guard.text_approval_inbox is None:
        raise ValueError("Owner-signed group text is not enabled.")
    with open_journal(settings.monitoring_dir) as journal, open_journal(guard.text_approval_inbox):
        policy = json.loads(validated_policy(settings, journal), object_pairs_hook=unique_keys)
    authority_material(settings)
    entries = parse_scope(settings, private_read(settings.allowlist, 1024 * 1024))
    return settings, policy, parse_group_policy(policy["group_text"], settings.allowlist_sha256, entries)


def enabled():
    try:
        load_enabled()
    except (ValueError, OSError, TypeError, RuntimeError):
        return False
    return True


def _read_at(directory, name, maximum):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory.fd)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or info.st_mode & 0o077):
            raise ValueError("Untrusted local approval or receipt.")
        data = stream.read(maximum + 1)
    if len(data) > maximum or not directory.is_current():
        raise ValueError("Untrusted local approval or receipt.")
    return data


def _arguments(args, sending):
    keys = {"approval_id", "group_name", "text"} if sending else {"approval_id"}
    if not isinstance(args, dict) or set(args) != keys or any(not isinstance(v, str) for v in args.values()):
        raise ValueError("Invalid group text arguments.")
    if not APPROVAL_ID.fullmatch(args["approval_id"]):
        raise ValueError("Use the exact ID provided by the owner.")
    if sending and (not args["text"].strip() or len(args["text"].encode()) > MAX_TEXT
                    or "\0" in args["text"] or not 1 <= len(args["group_name"].encode()) <= 160):
        raise ValueError("Invalid exact group name or text.")
    return args["approval_id"]


def _valid_receipt(result, approval_id, *, approval_sha=None):
    allowed = {"status", "code", "message_id", "approval_id", "approval_sha256", "terminal_warning"}
    if (not isinstance(result, dict) or set(result) - allowed
            or result.get("status") not in {"not_uploaded", "not_admitted", "accepted", "uncertain"}
            or result.get("approval_id") != approval_id
            or not isinstance(result.get("approval_sha256"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", result["approval_sha256"])
            or (approval_sha is not None and result["approval_sha256"] != approval_sha)):
        return {"status": "uncertain", "code": "receipt_unverified"}
    out = {"status": "not_sent" if result["status"] == "not_uploaded" else result["status"]}
    if result["status"] == "accepted":
        msgid = result.get("message_id")
        if not isinstance(msgid, str) or not MESSAGE_ID.fullmatch(msgid):
            return {"status": "uncertain", "code": "receipt_unverified"}
        out["message_id"] = msgid
        out["meaning"] = "WhatsApp server accepted; recipient delivery/read not verified."
    if result.get("code") in {"duplicate", "group_not_verified", "session_unverified", "local_guard",
                               "transport_uncertain", "local_history_warning", "approval_invalid", "approval_scope_or_payload", "authority_revoked", "journal_unverified"}:
        out["code"] = result["code"]
    if result["status"] == "not_admitted":
        if result.get("code") not in {"authority_revoked", "journal_unverified"}:
            return {"status": "uncertain", "code": "receipt_unverified"}
        out["meaning"] = ("This invocation did not reach submission; durable approval consumption was not confirmed. "
                          "Check status and resolve the guard. Do not retry; obtain fresh owner approval.")
    if result.get("code") == "duplicate":
        out["meaning"] = "This attempt did not send. Check the original approval status; do not retry."
    if result.get("terminal_warning") is True:
        out["terminal_warning"] = True
    return out


def _approval(settings, policy, groups, args, approval_id):
    try:
        jid = groups[args["group_name"]]
    except KeyError:
        raise ValueError("No uniquely approved group under that exact name.") from None
    with open_journal(settings.guarded_csv_receiver.text_approval_inbox) as inbox:
        raw = _read_at(inbox, approval_id + ".json", 4096)
        proof = _read_at(inbox, approval_id + ".sig", 64)
    record = json.loads(raw, object_pairs_hook=unique_keys)
    expected = {"version": 1, "operation": "wand-owner-group-text-v1", "approval_id": approval_id,
                "store": str(settings.store.resolve()), "account": policy["account"],
                "scope_sha256": settings.allowlist_sha256, "authority_sha256": _sha(authority_material(settings)),
                "group_jid": jid,
                "group_name": args["group_name"], "text_sha256": _sha(args["text"].encode())}
    if (len(proof) != 64 or not isinstance(record, dict) or set(record) != set(expected) | {"expires_at", "participant_version_id", "consent_mode"}
            or record.get("consent_mode") not in {"full_preview", "no_preview"}
            or (record.get("consent_mode") == "no_preview" and not policy["group_text"].get("allow_no_preview", False))
            or not isinstance(record.get("participant_version_id"), str)
            or not re.fullmatch(r"[A-Za-z0-9+/=_:.-]{1,160}", record["participant_version_id"])
            or type(record.get("version")) is not int or any(record[k] != v for k, v in expected.items())
            or type(record.get("expires_at")) is not int
            or not time.time() < record["expires_at"] <= time.time() + 1200):
        raise ValueError("The preserved owner approval does not match the exact final operation.")
    return raw, proof


def send(args):
    import base64
    approval_id = _arguments(args, True)
    settings, policy, groups = load_enabled()
    raw, signature = _approval(settings, policy, groups, args, approval_id)
    packet = json.dumps({"group_text": {"approval": base64.b64encode(raw).decode("ascii"),
                                        "signature": base64.b64encode(signature).decode("ascii"),
                                        "text": args["text"]}}, ensure_ascii=False).encode()
    with open_journal(settings.monitoring_dir) as journal:
        validated_policy(settings, journal)
        endpoint = journal.path / ".wand-group-v4.sock"
        info = os.stat(endpoint.name, dir_fd=journal.fd, follow_symlinks=False)
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError("The verified guarded receiver endpoint is not available.")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(48)
            # Failure before submitting any bytes is not a send attempt.
            conn.connect(str(endpoint))
            if not journal.is_current():
                raise ValueError("The verified guarded receiver journal changed.")
            try:
                conn.sendall(packet)
                conn.shutdown(socket.SHUT_WR)
                with conn.makefile("rb") as stream:
                    answer = stream.read(4097)
                if len(answer) > 4096:
                    raise ValueError("Invalid receiver receipt.")
                result = json.loads(answer, object_pairs_hook=unique_keys)
            except (OSError, ValueError, TypeError):
                return {"status": "uncertain", "code": "receipt_unverified", "next": "Check local status. Do not retry."}
    return _valid_receipt(result, approval_id, approval_sha=_sha(raw))


def status(args):
    approval_id = _arguments(args, False)
    settings, _, _ = load_enabled()
    with open_journal(settings.monitoring_dir) as journal:
        try:
            data = _read_at(journal, "wand-group-approval-" + approval_id + ".terminal", 4096)
        except FileNotFoundError:
            try:
                _read_at(journal, "wand-group-approval-" + approval_id + ".intent", 4096)
            except FileNotFoundError:
                return {"status": "not_found", "meaning": "No local receipt found. This is not proof of non-delivery."}
            return {"status": "uncertain", "meaning": "No terminal receipt. Do not retry."}
    return _valid_receipt(json.loads(data, object_pairs_hook=unique_keys), approval_id)
