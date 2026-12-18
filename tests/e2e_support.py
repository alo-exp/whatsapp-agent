"""Shared harness for the E2E-1 stdio tests (spec section 11, E2E-1).

Everything synthetic and temp-only: a temp store holding a wacli-schema
WAL sqlite DB (private 0600 sidecars), a fake AF_UNIX delegate daemon
bound on a short /tmp path and renamed to <store>/.send.sock, and a
config whose trusted_session block pins the SHA-256 of a synthetic host
UUID. The MCP server is started as a real subprocess via a bootstrap
that patches ONLY wand_trusted_send.read_platform_uuid (no env or config
hook); the negative-control bootstrap omits the patch entirely.

The writer connection stays open for the fixture's lifetime so the WAL
and SHM sidecars persist (sqlite would checkpoint-and-delete them on
last close); private_store would (rightly) fail closed without them.
"""
import hashlib
import json
import os
import select
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parents[0]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

UUID_UPPER = "A1B2C3D4-E5F6-4789-ABCD-EF0123456789"
MESSAGE_ID_OK = "E2EEXAMPLEID1234"

DM_ALICE = "15550101001@s.whatsapp.net"
DM_BOB = "15550101002@s.whatsapp.net"
DM_SAM1 = "15550102001@s.whatsapp.net"
DM_SAM2 = "15550102002@s.whatsapp.net"
GROUP_JID = "15550103001@g.us"

DDL = """
CREATE TABLE IF NOT EXISTS chats (
    jid TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    name TEXT,
    last_message_ts INTEGER,
    archived INTEGER NOT NULL DEFAULT 0,
    pinned INTEGER NOT NULL DEFAULT 0,
    muted_until INTEGER NOT NULL DEFAULT 0,
    unread INTEGER NOT NULL DEFAULT 0,
    unread_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS contacts (
    jid TEXT PRIMARY KEY,
    phone TEXT,
    push_name TEXT,
    full_name TEXT,
    first_name TEXT,
    business_name TEXT,
    system_name TEXT,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS groups (
    jid TEXT PRIMARY KEY,
    name TEXT,
    owner_jid TEXT,
    created_ts INTEGER,
    is_parent INTEGER NOT NULL DEFAULT 0,
    linked_parent_jid TEXT,
    left_at INTEGER,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS contact_aliases (
    jid TEXT PRIMARY KEY,
    alias TEXT NOT NULL,
    notes TEXT,
    updated_at INTEGER NOT NULL
);
"""


def host_hash(uuid_text=UUID_UPPER):
    return hashlib.sha256(uuid_text.upper().encode("utf-8")).hexdigest()


def bootstrap_patched(uuid_value=UUID_UPPER, extra_lines=()):
    """argv: python -I -B -c <bootstrap patching only read_platform_uuid>."""
    lines = [
        "import runpy, sys",
        "sys.path.insert(0, %r)" % str(ROOT),
        "sys.argv=[sys.argv[0]] + sys.argv[1:]",
        "import wand_trusted_send as _t",
        "_t.read_platform_uuid=lambda: %r" % uuid_value,
    ]
    lines.extend(extra_lines)
    lines.append("runpy.run_path(%r, run_name='__main__')"
                 % str(ROOT / "whatsapp_read.py"))
    return [sys.executable, "-I", "-B", "-c", "\n".join(lines) + "\n"]


def bootstrap_plugin_entry():
    """argv for the shipped plugin entry point, unmodified (F1a):
    python3 -I -B <root>/whatsapp_read.py, exactly as plugin.json runs it."""
    return [sys.executable, "-I", "-B", str(ROOT / "whatsapp_read.py")]


def bootstrap_unpatched():
    """Negative control: the real entry point, no patch of any kind."""
    return [sys.executable, "-I", "-B", str(ROOT / "whatsapp_read.py")]


class FakeDaemon(object):
    """AF_UNIX delegate thread: records requests/connections, replies ok."""

    def __init__(self):
        self.dir = tempfile.mkdtemp(dir="/tmp", prefix="wd-")
        self.path = os.path.join(self.dir, "s.sock")
        self.requests = []
        self.connections = 0
        self._lock = threading.Lock()
        self._handler = None
        self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._srv.bind(self.path)
        os.chmod(self.path, 0o600)
        self._srv.listen(16)
        self._srv.settimeout(0.2)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self):
        self._thread.start()
        return self

    def set_handler(self, fn):
        with self._lock:
            self._handler = fn

    def _loop(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._lock:
                self.connections += 1
            threading.Thread(target=self._handle, args=(conn,),
                             daemon=True).start()

    def _handle(self, conn):
        try:
            conn.settimeout(10)
            data = b""
            try:
                while True:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                    try:
                        json.loads(data.decode("utf-8"))
                        break
                    except ValueError:
                        continue
            except OSError:
                pass
            with self._lock:
                parsed = None
                try:
                    parsed = json.loads(data.decode("utf-8"))
                except Exception:
                    parsed = None
                self.requests.append(parsed)
                fn = self._handler
            if fn is None:
                to = parsed.get("to") if isinstance(parsed, dict) else None
                reply = {"ok": True, "sent": True, "id": MESSAGE_ID_OK,
                         "to": to}
            else:
                reply = fn(conn, parsed)
            if reply is not None:
                if isinstance(reply, bytes):
                    conn.sendall(reply)
                else:
                    conn.sendall(json.dumps(reply).encode("utf-8"))
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def close(self):
        self._stop.set()
        try:
            self._srv.close()
        except Exception:
            pass
        try:
            self._thread.join(timeout=2)
        except Exception:
            pass
        shutil.rmtree(self.dir, ignore_errors=True)


class StdioMcpClient(object):
    """Line-delimited JSON-RPC MCP client over a real stdio subprocess."""

    def __init__(self, argv, env, stderr_path):
        self._stderr_file = open(stderr_path, "w")
        self.proc = subprocess.Popen(
            argv, cwd=str(ROOT), stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=self._stderr_file,
            env=env, text=True, bufsize=1)
        self._next_id = 0
        self._buffer = ""

    def request(self, method, params, timeout=20):
        self._next_id += 1
        rid = self._next_id
        line = json.dumps({"jsonrpc": "2.0", "id": rid, "method": method,
                           "params": params}) + "\n"
        self.proc.stdin.write(line)
        self.proc.stdin.flush()
        deadline = time.monotonic() + timeout
        while True:
            if "\n" in self._buffer:
                raw, self._buffer = self._buffer.split("\n", 1)
                if raw.strip():
                    resp = json.loads(raw)
                    if resp.get("id") == rid:
                        return resp
                    continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError(
                    "timed out waiting for %s response; stderr tail: %s"
                    % (method, self._stderr_tail()))
            fd = self.proc.stdout.fileno()
            ready, _, _ = select.select([fd], [], [], remaining)
            if not ready:
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                raise AssertionError(
                    "server exited rc=%s waiting for %s; stderr tail: %s"
                    % (self.proc.poll(), method, self._stderr_tail()))
            self._buffer += chunk.decode("utf-8")

    def _stderr_tail(self):
        try:
            self._stderr_file.flush()
            text = Path(self._stderr_file.name).read_text(
                encoding="utf-8", errors="replace")
            return text[-2000:]
        except Exception:
            return "<unavailable>"

    def list_tools(self):
        resp = self.request("tools/list", {})
        return resp["result"]["tools"]

    def call_tool(self, name, arguments):
        resp = self.request("tools/call",
                            {"name": name, "arguments": arguments})
        if "result" not in resp:
            raise AssertionError("tools/call %s returned error: %s"
                                 % (name, resp))
        return resp["result"]

    def close(self):
        try:
            if self.proc.stdin and not self.proc.stdin.closed:
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            if self.proc.stdout and not self.proc.stdout.closed:
                self.proc.stdout.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=5)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass
            try:
                self.proc.wait(timeout=5)
            except Exception:
                pass
        try:
            self._stderr_file.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class E2eFixture(object):
    """Temp store + WAL DB + fake daemon + synthetic trusted config."""

    def __init__(self, skip_draft=False, host_uuid_text=None):
        self.root = Path(tempfile.mkdtemp(dir="/tmp", prefix="wc2-"))
        self._closed = False
        os.chmod(str(self.root), 0o700)
        self.store = self.root / "store"
        self.store.mkdir(mode=0o700)
        os.chmod(str(self.store), 0o700)
        self.journal = self.store / "trusted-journal"
        self.journal.mkdir(mode=0o700)
        os.chmod(str(self.journal), 0o700)
        self.monitoring = self.store / "monitoring-private"
        self.monitoring.mkdir(mode=0o700)
        os.chmod(str(self.monitoring), 0o700)
        self.db = self.store / "wacli.db"
        self._writer = sqlite3.connect(str(self.db))
        self._writer.execute("PRAGMA journal_mode=WAL")
        self._writer.execute("PRAGMA wal_autocheckpoint=0")
        self._writer.executescript(DDL)
        self._seed()
        self._writer.commit()
        self._chmod_db()
        self.daemon = FakeDaemon().start()
        # Bound on the short /tmp path; rename the bound socket file into
        # the store as .send.sock (the path call() dials, mode 0600).
        os.rename(self.daemon.path, str(self.store / ".send.sock"))
        self.daemon.path = str(self.store / ".send.sock")
        self.sock_path = self.store / ".send.sock"
        self.scope = self.root / "scope.json"
        self.scope.write_text(json.dumps(
            {"entries": [{"jid": GROUP_JID, "name": "Example Group"}]}))
        self.scope.chmod(0o600)
        self.config = self.root / "agent-config.json"
        self.write_config(skip_draft=skip_draft,
                            host_uuid_text=host_uuid_text)
        self.stderr_path = self.root / "server-stderr.log"
        self.stderr_path.chmod(0o600) if self.stderr_path.exists() else None

    def _seed(self):
        w = self._writer
        contacts = [
            (DM_ALICE, "+15550101001", None, "Alice Example", None, None, None),
            (DM_BOB, "+15550101002", None, "Bob Example", None, None, None),
            (DM_SAM1, None, None, "Sam Ambiguous", None, None, None),
            (DM_SAM2, None, None, "Sam Ambiguous", None, None, None),
        ]
        for jid, phone, push, full, first, business, system in contacts:
            w.execute(
                "INSERT INTO contacts(jid,phone,push_name,full_name,"
                "first_name,business_name,system_name,updated_at) "
                "VALUES(?,?,?,?,?,?,?,1)",
                (jid, phone, push, full, first, business, system))
            w.execute("INSERT INTO chats(jid,kind,name) VALUES(?,?,NULL)",
                      (jid, "dm",))
        w.execute(
            "INSERT INTO groups(jid,name,owner_jid,created_ts,is_parent,"
            "linked_parent_jid,left_at,updated_at) VALUES(?,?,?,?,0,NULL,"
            "NULL,1)", (GROUP_JID, "Example Group", DM_ALICE, 1))
        w.execute("INSERT INTO chats(jid,kind,name) VALUES(?,?,NULL)",
                  (GROUP_JID, "group"))

    def _chmod_db(self):
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(self.db) + suffix)
            if p.exists():
                os.chmod(str(p), 0o600)

    def write_config(self, skip_draft=False, host_uuid_text=None):
        value = {
            "store": str(self.store),
            "wacli": "/usr/bin/true",
            "allowlist": str(self.scope),
            "allowlist_sha256": hashlib.sha256(
                self.scope.read_bytes()).hexdigest(),
            "monitoring_dir": str(self.monitoring),
            "acknowledgment_owner": "primary",
            "trusted_session": {
                "enabled": True,
                "host_uuid_sha256": host_hash(
                    UUID_UPPER if host_uuid_text is None
                    else host_uuid_text),
                "journal_dir": str(self.journal),
                "skip_draft": bool(skip_draft),
            },
        }
        self.config.write_text(json.dumps(value))
        self.config.chmod(0o600)

    def env(self):
        return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "WHATSAPP_AGENT_CONFIG": str(self.config)}

    def start_client(self, argv):
        return StdioMcpClient(argv, self.env(), str(self.stderr_path))

    def journal_files(self):
        return sorted(p.name for p in self.journal.iterdir())

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self.daemon.close()
        except Exception:
            pass
        try:
            self._writer.close()
        except Exception:
            pass
        shutil.rmtree(str(self.root), ignore_errors=True)
