"""Local setup and doctor; not a tool exposed to the model over MCP."""
import argparse
import hashlib
import json
import os
import shlex
import shutil
import sqlite3
import stat
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from agent_config import BODY_SQL, ConfigError, load_config, load_scope, scope_where

MARKERS = ("PAUSED-FOR-RESTART", "RECEIVER-SUPERVISOR-HALTED.json")
MONITOR = "monitoring-private"


class SetupAction(Exception):
    """An actionable setup error without private data."""


def private(path, kind):
    info = path.lstat()
    if (not kind(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or (kind is stat.S_ISREG and info.st_nlink != 1)):
        raise ValueError("Expected an owner-only, non-linked local path.")
    return info


def missing(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    return False


def report(check, status, detail):
    return {"check": check, "status": status, "detail": detail}


def probe_store(store):
    private(store, stat.S_ISDIR)
    db = store / "wacli.db"
    private(db, stat.S_ISREG)
    with db.open("rb") as stream:
        header = stream.read(20)
    if len(header) != 20 or not header.startswith(b"SQLite format 3\0"):
        raise ValueError("Store has no compatible SQLite header.")
    if 2 in header[18:20]:
        for suffix in ("-wal", "-shm"):
            private(db.with_name(db.name + suffix), stat.S_ISREG)
    conn = sqlite3.connect(db.as_uri() + "?mode=ro&readonly_shm=1", uri=True, timeout=1)
    try:
        conn.execute("PRAGMA query_only=ON")
        # Compile the same reader schema contract without fetching any rows.
        conn.execute(
            "SELECT rowid,chat_jid,msg_id,ts,from_me,sender_name," + BODY_SQL
            + " FROM messages WHERE " + scope_where(1) + " LIMIT 0",
            ("0@s.whatsapp.net",))
    finally:
        conn.close()


def setup(args):
    config = Path(args.config).expanduser().absolute()
    try:
        parent = config.parent.resolve(strict=True)
    except FileNotFoundError:
        raise SetupAction("Create the config parent with mkdir -m 700 <private-directory>, then rerun setup.") from None
    private(parent, stat.S_ISDIR)
    if any((p / ".git").exists() for p in [parent, *parent.parents]):
        raise ValueError("Choose a private configuration directory outside Git.")
    store = Path(args.store).expanduser().absolute()
    scope = Path(args.allowlist).expanduser().absolute()
    cli = Path(args.wacli).expanduser().absolute() if args.wacli else shutil.which("wacli")
    if not cli or not Path(cli).is_file() or not os.access(cli, os.X_OK):
        raise ValueError("Supply the absolute path to an existing wacli executable.")
    try:
        probe_store(store)
    except (OSError, ValueError, sqlite3.Error):
        raise SetupAction("The local snapshot is missing, unreadable or incompatible. Prepare the existing private receiver store, then rerun setup.") from None
    private(scope, stat.S_ISREG)
    with scope.open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("The allowlist exceeds the setup size limit.")
    data = dict(store=str(store), wacli=str(cli), allowlist=str(scope),
                allowlist_sha256=hashlib.sha256(raw).hexdigest(),
                monitoring_dir=str(store / MONITOR), acknowledgment_owner="primary")
    # Same-filesystem temp file and exclusive link: never overwrite another
    # operator's config, and interruption cannot expose a partial config.
    fd, temp = tempfile.mkstemp(prefix=".wa-setup-", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(data, out, indent=2)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        load_scope(load_config(temp))
        os.link(temp, parent / config.name, follow_symlinks=False)
    finally:
        os.unlink(temp)
    print("New private config created. To enable the already-installed plugin in a new session:")
    print("export WHATSAPP_AGENT_CONFIG=" + shlex.quote(str(parent / config.name)))
    print("Run doctor to check your existing store before use. Nothing was linked or started.")


def create_monitor(settings):
    if settings.monitoring_dir != settings.store / MONITOR:
        return False
    fd = os.open(settings.store, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        locked = os.fstat(fd)
        observed = private(settings.store, stat.S_ISDIR)
        if (locked.st_dev, locked.st_ino) != (observed.st_dev, observed.st_ino):
            return False
        for name in MARKERS:
            try:
                os.stat(name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            return False
        os.mkdir(MONITOR, mode=0o700, dir_fd=fd)
        private(settings.monitoring_dir, stat.S_ISDIR)
        return True
    finally:
        os.close(fd)


def doctor(args):
    results = []
    try:
        path = Path(args.config or os.environ.get("WHATSAPP_AGENT_CONFIG", "")).expanduser()
        if not path.is_absolute():
            raise ValueError
        private(path, stat.S_ISREG)
        settings = load_config(path)
        results.append(report("config", "ok", "Owner-only configuration is valid."))
    except (OSError, ValueError, RuntimeError):
        return [report("config", "action", "Select a valid owner-only config with --config or WHATSAPP_AGENT_CONFIG.")]
    try:
        scope_info = private(settings.allowlist, stat.S_ISREG)
        if scope_info.st_size > 1024 * 1024:
            raise ValueError
        load_scope(settings)
        results.append(report("scope", "ok", "Approved chat list matches its configured digest."))
    except (OSError, ValueError):
        results.append(report("scope", "action", "Restore or explicitly review the original approved scope."))
    exe = Path(settings.wacli)
    if exe.is_file() and os.access(exe, os.X_OK):
        results.append(report("wacli", "ok", "Configured executable is present."))
    else:
        results.append(report("wacli", "action", "Check the configured executable path; nothing will be installed."))
    if not any(x["status"] == "action" for x in results):
        try:
            probe_store(settings.store)
            results.append(report("store", "ok", "Local snapshot is readable and its schema is compatible."))
        except (OSError, ValueError, sqlite3.Error):
            results.append(report("store", "action", "Check snapshot files, permissions and receiver on the authorized host."))
    if not any(x["status"] == "action" for x in results):
        try:
            if any(not missing(settings.store / name) for name in MARKERS):
                results.append(report("receiver", "action", "Receiver has a pause or halt marker. Ask its operator to review it."))
        except OSError:
            results.append(report("receiver", "action", "Receiver markers could not be checked. No repair attempted."))
    try:
        private(settings.monitoring_dir, stat.S_ISDIR)
        results.append(report("monitoring", "ok", "Owner-only monitoring directory is present."))
    except FileNotFoundError:
        if (args.fix and not any(x["status"] == "action" for x in results)):
            try:
                if create_monitor(settings):
                    results.append(report("monitoring", "fixed", "Created the missing owner-only default monitoring directory."))
                    return results
            except OSError:
                pass
        results.append(report("monitoring", "action", "Missing monitoring directory affects collector operation, not plugin snapshot reads. --fix can create only the default directory for a compatible snapshot without a halt."))
    except (OSError, ValueError):
        results.append(report("monitoring", "action", "Monitoring location is unsafe or unreadable. It was left untouched."))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    new = sub.add_parser("setup", help="Create a private config from an existing store and approved allowlist")
    for arg in ("--config", "--store", "--allowlist"):
        new.add_argument(arg, required=True)
    new.add_argument("--wacli", help="Existing executable; defaults to wacli on PATH")
    check = sub.add_parser("doctor", help="Check setup without reading any message rows")
    check.add_argument("--config")
    check.add_argument("--fix", action="store_true", help="Create only a missing default owner-only monitoring directory")
    args = parser.parse_args()
    if args.command == "setup":
        try:
            setup(args)
            return 0
        except SetupAction as exc:
            print(str(exc), file=sys.stderr)
        except FileExistsError:
            print("A config already exists at that location; it was not changed.", file=sys.stderr)
        except (OSError, ValueError, RuntimeError):
            print("Setup could not create a config. Use an existing owner-only directory, store, approved allowlist and executable.", file=sys.stderr)
        return 2
    results = doctor(args)
    compatible = any(x["check"] == "store" and x["status"] == "ok" for x in results)
    print(json.dumps({"checks": results, "live_receiver": "not verified",
                      "read_only_snapshot": "compatible" if compatible else "not verified"}))
    return 2 if any(x["status"] == "action" for x in results) else 0


if __name__ == "__main__":
    sys.exit(main())
