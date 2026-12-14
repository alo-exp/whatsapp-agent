"""Wand's explicitly scoped local archive reader. Not an MCP tool."""
import argparse
from contextlib import contextmanager
import datetime
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import re
import stat
import uuid
import unicodedata
import sys
import time

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from agent_config import BODY_SQL, EXCLUSIONS_SQL, JID_PATTERN, load_config, load_scope
from whatsapp_read import _Fail, _check_private_dir, _check_private_file

MAX_WINDOW = 31 * 86400
MAX_UNIX = 253402300799
TEXT_CHUNK = 8192
MAX_PAGE = 30


class ArchiveError(Exception):
    pass


def selector(args, names):
    if args.jid is not None:
        if args.jid in names:
            return args.jid
        raise ArchiveError("unknown_approved_chat")
    term = args.chat.casefold()
    matches = [jid for jid, name in names.items() if name.casefold() == term]
    if len(matches) != 1:
        raise ArchiveError("ambiguous_approved_chat" if matches else "unknown_approved_chat")
    return matches[0]


def store_identity(info):
    birth = getattr(info, "st_birthtime_ns", getattr(info, "st_birthtime", None))
    generation = getattr(info, "st_gen", None)
    # Never use ctime/mtime: appending to the same store is expected.
    raw = repr((info.st_dev, info.st_ino, birth, generation)).encode("ascii")
    return hashlib.sha256(b"wand-archive-store-v1:" + raw).hexdigest()


@contextmanager
def database(settings, *, expected=None):
    store = settings.store
    db = store / "wacli.db"
    _check_private_dir(store, "Snapshot unavailable.")
    _check_private_file(db)
    token = store_identity(db.lstat())
    if expected is not None and expected != token:
        raise ArchiveError("store_identity_mismatch")
    with db.open("rb") as stream:
        header = stream.read(20)
    if len(header) < 20 or not header.startswith(b"SQLite format 3\0"):
        raise ArchiveError("snapshot_unavailable")
    if 2 in header[18:20]:
        for suffix in ("-wal", "-shm"):
            _check_private_file(db.with_name(db.name + suffix))
    conn = sqlite3.connect(db.as_uri() + "?mode=ro&readonly_shm=1", uri=True,
                           isolation_level=None, timeout=2)
    try:
        deadline = time.monotonic() + 8
        conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("BEGIN")
        if store_identity(db.lstat()) != token:
            raise ArchiveError("store_identity_mismatch")
        yield conn, token
        if store_identity(db.lstat()) != token:
            raise ArchiveError("store_identity_mismatch")
    finally:
        conn.close()


def identifier(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value) else None


def safe_label(value, limit):
    if not isinstance(value, str):
        return None
    result = "".join(ch for ch in value if not unicodedata.category(ch).startswith("C") or ch == "\u200d")
    return result[:limit] or None


def timed(row, name):
    (rid, mid, ts, from_me, sender, sender_jid, quote_id, reaction_id,
     emoji, media_type, filename, excerpt, full_len) = row
    basename = filename.replace("\\", "/").rsplit("/", 1)[-1] if isinstance(filename, str) else None
    return {
        "rowid": rid, "msg_id": mid, "sent_ts": ts,
        "sent_at_utc": datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).isoformat(),
        "from_me": bool(from_me), "sender_name": (sender or "")[:256], "chat_name": name,
        "sender_jid": (sender_jid or "")[:128],
        "quoted_msg_id": identifier(quote_id),
        "reaction_to_id": identifier(reaction_id), "reaction_emoji": safe_label(emoji, 32),
        "media_type": identifier(media_type), "filename": safe_label(basename, 160),
        "text": excerpt, "text_truncated": full_len > len(excerpt),
    }


def configured(*, allow_archive_job=False):
    cfg = os.environ.get("WHATSAPP_AGENT_CONFIG", "")
    if not os.path.isabs(cfg):
        raise ArchiveError("snapshot_or_scope_unavailable")
    _check_private_file(cfg)
    return load_config(cfg, allow_archive_job=allow_archive_job)


def exact_group(args, settings):
    wanted = args.chat.casefold()
    if (not wanted.strip() or len(wanted) > 256 or len(args.confirm_chat) > 256
            or wanted != args.confirm_chat.casefold()):
        raise ArchiveError("exact_confirmation_required")
    with database(settings) as (conn, _):
        # Matches full Unicode names, only in chat metadata and only for groups.
        conn.create_function("matches_label", 1, lambda label: int(
            isinstance(label, str) and len(label) <= 256 and label.casefold() == wanted))
        rows = conn.execute(
            "SELECT jid,name FROM chats WHERE kind=? AND matches_label(name)=1 LIMIT 2",
            (args.kind,)).fetchall()
    if not rows:
        raise ArchiveError("no_exact_group_match")
    if len(rows) != 1:
        raise ArchiveError("ambiguous_exact_group")
    jid, name = rows[0]
    if not isinstance(jid, str) or not jid.endswith("@g.us") or not re.fullmatch(JID_PATTERN, jid):
        raise ArchiveError("invalid_group_metadata")
    return jid, name


def write_job(args, settings, jid, name):
    if args.jid != jid:
        raise ArchiveError("verified_group_mismatch")
    requested = Path(args.job_dir).expanduser()
    if not requested.is_absolute() or requested.name in ("", ".."):
        raise ArchiveError("invalid_job_directory")
    target = requested.parent.resolve(strict=True) / requested.name
    if any((p / ".git").exists() for p in [target.parent, *target.parent.parents]):
        raise ArchiveError("invalid_job_directory")
    store = settings.store.resolve(strict=True)
    if target == store or store in target.parents:
        raise ArchiveError("invalid_job_directory")
    _check_private_dir(target.parent, "Job parent must be owner-only.")
    parent = os.open(target.parent, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    job = None
    made = False
    created = []
    try:
        info = os.fstat(parent)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise ArchiveError("invalid_job_directory")
        os.mkdir(target.name, 0o700, dir_fd=parent)
        made = True
        job = os.open(target.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=parent)
        scope = json.dumps({"entries": [{"jid": jid, "name": name}]}, ensure_ascii=True).encode()
        config = {
            "archive_job_only": True, "store": str(store), "wacli": settings.wacli,
            "allowlist": str(target / "allowlist.json"),
            "allowlist_sha256": hashlib.sha256(scope).hexdigest(),
            "monitoring_dir": str(store / ("archive-unused-" + uuid.uuid4().hex)),
            "acknowledgment_owner": "archive-read-only", "expected_groups": 1,
            "expected_direct_chats": 0,
        }
        for filename, data in (("allowlist.json", scope), ("agent.json", json.dumps(config).encode())):
            fd = os.open(filename, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=job)
            created.append(filename)
            with os.fdopen(fd, "wb") as out:
                out.write(data)
    except (OSError, ValueError):
        if job is not None:
            for filename in created:
                os.unlink(filename, dir_fd=job)
        if made:
            os.rmdir(target.name, dir_fd=parent)
        raise ArchiveError("job_directory_unavailable") from None
    finally:
        if job is not None:
            os.close(job)
        os.close(parent)
    return {"status": "archive_job_created", "config_filename": "agent.json"}


def archive(args):
    if args.command == "read" and not (
        0 <= args.start < args.end <= MAX_UNIX
        and args.end - args.start <= MAX_WINDOW
        and 1 <= args.limit <= MAX_PAGE
        and 0 <= args.after_rowid <= args.through_rowid < 2**63
    ):
        raise ArchiveError("invalid_window_or_bounds")
    if args.command == "message" and not (
        0 < args.rowid <= args.through_rowid < 2**63 and 0 <= args.offset < 2**31
    ):
        raise ArchiveError("invalid_row_or_offset")
    settings = configured(allow_archive_job=True)
    _check_private_file(settings.allowlist)
    if settings.allowlist.stat().st_size > 1024 * 1024:
        raise ArchiveError("snapshot_or_scope_unavailable")
    names = {item["jid"]: item["name"] for item in load_scope(settings)}
    jid = selector(args, names)
    name = names[jid]
    where = "chat_jid=? AND " + EXCLUSIONS_SQL
    # Bound to supported valid timestamps. Don't infer what wasn't stored.
    where += " AND typeof(ts)='integer' AND ts BETWEEN 0 AND " + str(MAX_UNIX)
    meta = {"source": "stored_snapshot_only", "chat_name": name}
    with database(settings, expected=getattr(args, "expect_store_identity", None)) as (conn, identity):
        if args.command == "coverage":
            first, last, cap, count = conn.execute(
                "SELECT min(ts),max(ts),coalesce(max(rowid),0),count(*) FROM messages WHERE " + where,
                (jid,)).fetchone()
            return {**meta, "earliest_ts": first, "latest_ts": last,
                    "snapshot_rowid": cap, "stored_count": count, "store_identity": identity}
        if args.command == "message":
            row = conn.execute(
                "SELECT msg_id,substr(" + BODY_SQL + ",?,?),length(" + BODY_SQL
                + ") FROM messages WHERE " + where + " AND rowid=? AND rowid<=?",
                (args.offset + 1, TEXT_CHUNK, jid, args.rowid, args.through_rowid)).fetchone()
            if row is None:
                raise ArchiveError("message_not_available_in_approved_chat")
            mid, body, size = row
            nx = args.offset + len(body)
            return {**meta, "msg_id": mid, "rowid": args.rowid, "text": body,
                    "text_truncated": nx < size, "next_offset": nx if nx < size else None}
        columns = {row[1] for row in conn.execute("PRAGMA table_info(messages)")}
        sender_id = "sender_jid" if "sender_jid" in columns else "NULL"
        def col(name, limit):
            if name not in columns:
                return "NULL"
            return f"CASE WHEN length({name})<={limit} THEN {name} ELSE NULL END"

        optional_metadata = ",".join(col(col_name, lim) for col_name, lim in (
            ("quoted_msg_id", 129), ("reaction_to_id", 129), ("reaction_emoji", 64),
            ("media_type", 129), ("filename", 1024)))
        rows = conn.execute(
            "SELECT rowid,msg_id,ts,from_me,sender_name," + sender_id + "," + optional_metadata + ",substr(" + BODY_SQL
            + ",1,?),length(" + BODY_SQL + ") FROM messages WHERE " + where
            + " AND ts>=? AND ts<? AND rowid>? AND rowid<=? ORDER BY rowid ASC LIMIT ?",
            (TEXT_CHUNK, jid, args.start, args.end, args.after_rowid,
             args.through_rowid, args.limit + 1)).fetchall()
        page = [timed(row, name) for row in rows[:args.limit]]
        return {**meta, "start_ts_inclusive": args.start, "end_ts_exclusive": args.end,
                "snapshot_rowid": args.through_rowid, "messages": page,
                "next_after_rowid": page[-1]["rowid"] if len(rows) > args.limit else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("coverage", "read", "message"):
        p = sub.add_parser(command)
        choose = p.add_mutually_exclusive_group(required=True)
        choose.add_argument("--chat", help="Exact approved display name, case insensitive")
        choose.add_argument("--jid", help="Exact approved JID, only for operator-verified aliases")
        if command != "coverage":
            p.add_argument("--through-rowid", type=int, required=True, help="Use the value from coverage")
            p.add_argument("--expect-store-identity", help="Optional store identity from coverage")
        if command == "read":
            p.add_argument("--start", type=int, required=True, help="Inclusive UNIX seconds")
            p.add_argument("--end", type=int, required=True, help="Exclusive UNIX seconds; max 31 days")
            p.add_argument("--after-rowid", type=int, default=0)
            p.add_argument("--limit", type=int, default=12)
        if command == "message":
            p.add_argument("--rowid", type=int, required=True)
            p.add_argument("--offset", type=int, default=0)
    for command in ("resolve", "prepare-job"):
        p = sub.add_parser(command, help="Local exact-name operator approval only")
        p.add_argument("--chat", required=True)
        p.add_argument("--confirm-chat", required=True)
        p.add_argument("--kind", choices=("group",), required=True)
        if command == "prepare-job":
            p.add_argument("--jid", required=True)
            p.add_argument("--job-dir", required=True)
    args = parser.parse_args()
    try:
        if args.command in ("resolve", "prepare-job"):
            settings = configured()
            jid, name = exact_group(args, settings)
            out = ({"jid": jid, "chat_name": name} if args.command == "resolve"
                   else write_job(args, settings, jid, name))
        else:
            out = archive(args)
    except ArchiveError as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    except (_Fail, sqlite3.Error, ValueError, OSError, OverflowError):
        print(json.dumps({"error": "snapshot_or_scope_unavailable"}))
        return 2
    print(json.dumps(out, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
