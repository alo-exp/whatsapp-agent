"""One private WhatsApp receiver, supervised without authentication or data changes.

Run with python3 receiver_supervisor.py [--config /absolute/agent-config.json].
Configuration is explicit, environment-selected, or adjacent; it never infers a
private store. All controlled
stops return zero, including persistent halts. A launchd KeepAlive SuccessfulExit
false policy may recover a crashed wrapper, but must not undo a pause or halt.
SIGINT/SIGTERM stop only this wrapper's child; use PAUSED-FOR-RESTART before a
persistent deliberate stop. After diagnosis and explicit operator approval,
remove RECEIVER-SUPERVISOR-HALTED.json to resume. Neither marker is self-cleared.

The child stays in launchd's inherited process group; AbandonProcessGroup=false
is required for launchd to clean up descendants if the wrapper itself crashes.
No process is found or killed by PID from disk or doctor output.
"""
import errno
import argparse
import fcntl
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import time
from agent_config import ConfigError, Settings, load_config


LOCK = "receiver-supervisor.lock"
HEALTH_LOG = "receiver-supervisor.private.ndjson"
STDOUT_LOG = "receiver-stdout.private.log"
EVENT_LOG = "sync-events.private.ndjson"
HALT_MARKER = "RECEIVER-SUPERVISOR-HALTED.json"
PAUSE_MARKER = "PAUSED-FOR-RESTART"
BUDGET = 5 * 1024**3
STORAGE_PROBE_TIMEOUT = 30.0
STORAGE_PROBE_SLICE = 0.5
STORAGE_PROBE_SLOW_AFTER = 5.0
ENV_REMOVE = ("WACLI_READONLY", "WACLI_ACCOUNT", "WACLI_EVENTS",
              "WACLI_SYNC_MAX_MESSAGES", "WACLI_SYNC_MAX_DB_SIZE")
FATAL_EVENTS = frozenset(("logged_out", "temporary_ban", "stream_replaced",
                          "client_outdated", "session_revoked", "auth_failure",
                          "authentication_failed", "permission_denied", "policy_denied"))


class Halt(Exception):
    """A fixed, non-sensitive reason that requires operator-approved resume."""


class Stop(Exception):
    """A deliberate signal, existing halt, or persistent pause."""


class StorageProbeError(Exception):
    """Only fixed reason codes cross the disk-probe diagnostic boundary."""
    REASONS = frozenset(("storage_probe_timeout", "storage_probe_permission_denied",
                         "storage_probe_invalid_output", "storage_probe_entry_disappeared",
                         "storage_probe_mixed_errors", "storage_probe_unknown_error",
                         "storage_probe_unavailable", "storage_probe_cleanup_failed"))

    def __init__(self, reason):
        self.reason = reason if reason in self.REASONS else "storage_check_failed"
        super().__init__(self.reason)


def receiver_environment(store):
    env = os.environ.copy()
    for key in ENV_REMOVE:
        env.pop(key, None)
    env["WACLI_STORE_DIR"] = str(store)
    return env


def receiver_command(store, wacli, *, guarded=()):
    return [wacli, "--events", "--store", str(store), "sync", "--follow",
            "--download-media", "--presence-mode", "normal", "--max-messages", "0",
            "--max-reconnect", "0", "--stale-threshold", "2m", *guarded]


def readonly_doctor(store, wacli):
    # A fixed-store local read, without a shell-wrapper/runtime dependency.
    env = receiver_environment(store)
    env["WACLI_READONLY"] = "1"
    result = subprocess.run([wacli, "--store", str(store), "--read-only", "--json", "doctor"],
                            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, timeout=20, check=True, text=True)
    return json.loads(result.stdout)["data"]


def _probe_error(exc):
    reason = "storage_probe_permission_denied" if exc.errno in (errno.EACCES, errno.EPERM) else "storage_probe_unavailable"
    return StorageProbeError(reason)


def _storage_result(store, check, record, launch, clock):
    """Own and reap one readonly counter; cancellation never signals the receiver."""
    env = os.environ.copy()
    env.update(LC_ALL="C", LANG="C")
    command = ["/usr/bin/du", "-sk", str(store)]
    probe = None
    communicated = False
    slow = False
    started = clock()

    def report(event, **fields):
        # Reporting cannot replace a deliberate stop or security halt.
        try:
            record(event, probe_pid=probe.pid, elapsed_seconds=round(clock() - started, 3), **fields)
        except Exception:
            pass

    try:
        check()
        try:
            probe = launch(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, env=env, text=True, errors="replace", close_fds=True)
        except OSError as exc:
            raise _probe_error(exc) from None
        while True:
            check()
            elapsed = clock() - started
            if elapsed >= STORAGE_PROBE_SLOW_AFTER and not slow:
                slow = True
                report("storage_probe_slow")
            remaining = STORAGE_PROBE_TIMEOUT - elapsed
            expired = remaining <= 0
            if expired and probe.poll() is None:
                report("storage_probe_deadline", outcome="still_running")
                raise StorageProbeError("storage_probe_timeout")
            try:
                # Parent scheduling/IO delays can outlast an already-exited child.
                # Resolve its full output once; never extend a running counter.
                drain_timeout = STORAGE_PROBE_SLICE if expired else min(STORAGE_PROBE_SLICE, remaining)
                output, errors = probe.communicate(timeout=drain_timeout)
            except subprocess.TimeoutExpired:
                if expired:
                    report("storage_probe_deadline", outcome="exited_incomplete")
                    raise StorageProbeError("storage_probe_timeout") from None
                continue
            except OSError as exc:
                raise _probe_error(exc) from None
            communicated = True
            check()
            if expired:
                report("storage_probe_deadline", outcome="exited_drained")
            elapsed = clock() - started
            if elapsed >= STORAGE_PROBE_SLOW_AFTER and not slow:
                slow = True
                report("storage_probe_slow")
            result = subprocess.CompletedProcess(command, probe.returncode, stdout=output, stderr=errors)
            return result, probe.pid, elapsed
    finally:
        pending = sys.exc_info()[1]
        cleanup_failed = False
        if probe is not None:
            if not communicated:
                try:
                    if probe.poll() is None:
                        try:
                            probe.kill()
                        except ProcessLookupError:
                            pass
                    try:
                        probe.communicate(timeout=1)
                    except subprocess.TimeoutExpired:
                        probe.wait(timeout=1)
                except (OSError, subprocess.TimeoutExpired):
                    cleanup_failed = True
                finally:
                    for stream in (probe.stdout, probe.stderr):
                        if stream is not None:
                            try:
                                stream.close()
                            except OSError:
                                pass
            if slow:
                report("storage_probe_finished")
            if cleanup_failed:
                report("storage_probe_cleanup_failed")
                if not isinstance(pending, (Stop, Halt)):
                    raise StorageProbeError("storage_probe_cleanup_failed") from None


def store_usage(store, check=None, record=None, launch=None, clock=None):
    """A complete count or fixed error, with a cancellable 30-second deadline.

    Probe metadata exposes only its owned PID and elapsed time. Each successful
    count records actual completion latency; slow probes also report while still
    running. At expiry, an already-exited child gets one bounded EOF drain.
    Output and diagnostics never become lifecycle-log fields.
    """
    report = record or (lambda *a, **k: None)
    result, probe_pid, elapsed = _storage_result(store, check or (lambda: None), report,
                                                launch or subprocess.Popen, clock or time.monotonic)
    failure = None
    if result.returncode != 0 or result.stderr != "":
        if result.returncode != 1 or not isinstance(result.stderr, str) or not result.stderr:
            raise StorageProbeError("storage_probe_unknown_error")
        kinds = set()
        for line in result.stderr.splitlines():
            path, separator, message = line[4:].rpartition(": ") if line.startswith("du: ") else ("", "", "")
            if (separator and path.startswith(str(store) + "/")
                    and message == "No such file or directory"):
                kinds.add("storage_probe_entry_disappeared")
            elif separator and message in ("Permission denied", "Operation not permitted"):
                kinds.add("storage_probe_permission_denied")
            else:
                kinds.add("storage_probe_unknown_error")
        failure = kinds.pop() if len(kinds) == 1 else "storage_probe_mixed_errors"
        if failure != "storage_probe_entry_disappeared":
            raise StorageProbeError(failure)
    # A successful du -sk emits exactly one ASCII count and the requested root.
    # Validate even failed output: a malformed or negative partial count cannot
    # qualify for a disappearing-entry retry.
    output = result.stdout
    if not isinstance(output, str) or not output.endswith("\n"):
        raise StorageProbeError("storage_probe_invalid_output")
    count, separator, root = output[:-1].partition("\t")
    if (not separator or not count or any(c < "0" or c > "9" for c in count)
            or root != str(store)):
        raise StorageProbeError("storage_probe_invalid_output")
    if failure:
        raise StorageProbeError(failure)
    try:
        report("storage_probe_complete", probe_pid=probe_pid, elapsed_seconds=round(elapsed, 3))
    except Exception:
        pass
    return int(count) * 1024


def fatal_event_reason(event):
    """Inspect structured connection metadata; never retain arbitrary error text."""
    if not isinstance(event, dict):
        return None
    name = event.get("event")
    if isinstance(name, str) and name in FATAL_EVENTS:
        return "fatal_event_" + name
    # Some versions put a named failure/errno on a generic connection event.
    if name in ("connect_failure", "stream_error", "error", "disconnected"):
        data = event.get("data")
        sources = (event, data) if isinstance(data, dict) else (event,)
        for source in sources:
            for value in (source.get("code"), source.get("reason")):
                if isinstance(value, str) and value in FATAL_EVENTS:
                    return "fatal_event_" + value
                if value in ("EACCES", "EPERM"):
                    return "fatal_event_permission_denied"
    return None


class EventTail:
    """Read only bytes appended after this child's launch boundary.

    Rotation, truncation or rewriting fail closed: provenance is then uncertain.
    Historical records are never replayed, including after file replacement.
    """
    def __init__(self, stream):
        self.fd = stream.fileno()
        self.offset = os.fstat(self.fd).st_size
        self.partial = b""
        self._remember_boundary()

    def _remember_boundary(self):
        self.boundary_start = max(0, self.offset - 64)
        self.boundary = os.pread(self.fd, self.offset - self.boundary_start, self.boundary_start)

    def check(self):
        size = os.fstat(self.fd).st_size
        if size < self.offset:
            raise Halt("event_log_truncated")
        if os.pread(self.fd, len(self.boundary), self.boundary_start) != self.boundary:
            raise Halt("event_log_rewritten")
        data = os.pread(self.fd, min(size - self.offset, 256 * 1024), self.offset)
        self.offset += len(data)
        self._remember_boundary()
        for part in data.splitlines(keepends=True):
            complete = part.endswith(b"\n")
            self.partial += part
            if len(self.partial) > 64 * 1024:
                raise Halt("event_record_oversized")
            if complete:
                try:
                    reason = fatal_event_reason(json.loads(self.partial))
                except (ValueError, UnicodeError, TypeError):
                    reason = None
                if reason:
                    raise Halt(reason)
                self.partial = b""


class Supervisor:
    def __init__(self, store=None, doctor=None, launch=None, usage=None,
                 clock=None, wait=None, poll_interval=1.0, sample_interval=10.0,
                 retry_delays=(5, 10, 20, 40, 60), settings=None, wacli=None,
                 storage_limit_bytes=None):
        if settings is not None:
            if not isinstance(settings, Settings) or any(value is not None for value in (store, wacli, storage_limit_bytes)):
                raise ConfigError("Receiver configuration ambiguous or invalid.")
            store, wacli, storage_limit_bytes = settings.store, settings.wacli, settings.storage_limit_bytes
        if not isinstance(store, (str, Path)) or not str(store) or "\0" in str(store):
            raise ConfigError("Receiver store path invalid.")
        self.store = Path(store).expanduser()
        if not self.store.is_absolute():
            raise ConfigError("Receiver store must be absolute.")
        if not isinstance(wacli, str) or not wacli or "\0" in wacli or not Path(wacli).is_absolute():
            raise ConfigError("Receiver executable must be absolute.")
        self.wacli = wacli
        self.settings = settings
        self.storage_limit_bytes = BUDGET if settings is None and storage_limit_bytes is None else storage_limit_bytes
        if self.storage_limit_bytes is not None and (
                type(self.storage_limit_bytes) is not int or self.storage_limit_bytes <= 0):
            raise ConfigError("Receiver storage budget must be a positive integer or null.")
        self.doctor = doctor or (lambda: readonly_doctor(self.store, self.wacli))
        self.launch = launch or subprocess.Popen
        self.usage = usage or (lambda: store_usage(self.store, check=self._local_controls,
                                                 record=self._safe_record, clock=self.clock))
        self.clock = clock or time.monotonic
        self.stop_requested = False
        self.wait = wait or time.sleep
        self.poll_interval = poll_interval
        self.sample_interval = sample_interval
        self.retry_delays = tuple(retry_delays)
        self.directory_fd = None
        self.identity = None
        self.files = {}
        self.child = None
        self.tail = None
        self.next_storage_check = 0.0

    def request_stop(self, *_args):
        """Signal-safe intent only; the run loop stops/reaps its exact child."""
        self.stop_requested = True

    def _validate_store(self):
        info = self.store.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise Halt("store_security")
        identity = (info.st_dev, info.st_ino)
        if self.identity is not None and self.identity != identity:
            raise Halt("store_replaced")
        if self.directory_fd is None:
            self.directory_fd = os.open(str(self.store), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
            opened = os.fstat(self.directory_fd)
            if (opened.st_dev, opened.st_ino) != identity:
                raise Halt("store_replaced")
            if opened.st_uid != os.getuid() or stat.S_IMODE(opened.st_mode) != 0o700:
                raise Halt("store_security")
            self.identity = identity

    @staticmethod
    def _validate_private(info):
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            raise Halt("private_file_security")

    def _open_private(self, name):
        fd = os.open(name, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600, dir_fd=self.directory_fd)
        try:
            self._validate_private(os.fstat(fd))
            stream = os.fdopen(fd, "a+b", buffering=0)
        except BaseException:
            os.close(fd)
            raise
        self.files[name] = stream
        return stream

    def _validate_files(self):
        for name, stream in self.files.items():
            info = os.fstat(stream.fileno())
            linked = os.stat(name, dir_fd=self.directory_fd, follow_symlinks=False)
            self._validate_private(info)
            if (info.st_dev, info.st_ino) != (linked.st_dev, linked.st_ino):
                raise Halt("private_file_replaced")

    def _marker_present(self, name):
        try:
            os.stat(name, dir_fd=self.directory_fd, follow_symlinks=False)
            return True
        except FileNotFoundError:
            return False

    def _record(self, event, **fields):
        self._validate_store()
        self._validate_files()
        entry = dict(event=event, at=time.time(), supervisor_pid=os.getpid(), **fields)
        self.files[HEALTH_LOG].write((json.dumps(entry, sort_keys=True) + "\n").encode("utf-8"))

    def _local_controls(self):
        if self.stop_requested:
            raise Stop("signal")
        self._validate_store()
        self._validate_files()
        if self._marker_present(PAUSE_MARKER):
            raise Stop("paused")
        if self._marker_present(HALT_MARKER):
            raise Stop("existing_halt")

    def _sample_usage(self):
        retry_reason = None
        for attempt in (1, 2):
            try:
                used = self.usage()
            except StorageProbeError as exc:
                self._local_controls()
                if attempt == 1 and exc.reason in (
                        "storage_probe_entry_disappeared", "storage_probe_timeout"):
                    retry_reason = ("timeout" if exc.reason == "storage_probe_timeout"
                                    else "entry_disappeared")
                    self._record("storage_probe_retry", reason=retry_reason, attempt=2)
                    self._local_controls()
                    continue
                reason = ("storage_probe_entry_disappeared_repeated" if
                          exc.reason == "storage_probe_entry_disappeared" else exc.reason)
                raise Halt(reason) from None
            except (Stop, Halt):
                raise
            except Exception:
                self._local_controls()
                raise Halt("storage_check_failed") from None
            self._local_controls()
            if not isinstance(used, int) or isinstance(used, bool) or used < 0:
                raise Halt("storage_check_failed")
            if attempt == 2:
                self._record("storage_probe_recovered", reason=retry_reason, attempt=2)
            return used

    def _controls(self, force_storage=False):
        self._local_controls()
        if self.storage_limit_bytes is None:
            return
        if force_storage or self.clock() >= self.next_storage_check:
            used = self._sample_usage()
            self.next_storage_check = self.clock() + self.sample_interval
            if used >= self.storage_limit_bytes:
                raise Halt("storage_limit")

    def _guarded_launch_context(self, env):
        if self.settings is None or self.settings.guarded_csv_receiver is None:
            from contextlib import nullcontext
            return nullcontext(((), ()))
        try:
            from guarded_receiver_config import guarded_launch
        except ImportError:
            raise Halt("guarded_receiver_runtime_unavailable") from None
        return guarded_launch(self.settings, env)

    def _preflight(self):
        try:
            status = self.doctor()
        except Exception:
            if self.stop_requested:
                raise Stop("signal") from None
            raise Halt("doctor_failed") from None
        self._controls(force_storage=True)
        if not isinstance(status, dict):
            raise Halt("doctor_invalid")
        if status.get("session_revoked") is True:
            raise Halt("session_revoked")
        if status.get("authenticated") is not True:
            raise Halt("authentication_required")
        if status.get("lock_held") is True:
            raise Halt("independent_store_owner")
        if status.get("session_revoked") is not False or status.get("lock_held") is not False:
            raise Halt("doctor_invalid")

    def _stop_child(self, reason):
        child = self.child
        if child is None:
            return True
        # At most one bounded cleanup attempt, including cleanup-error paths.
        self.child = None
        # Never signal a previously reaped PID. The Popen object owns this child.
        try:
            if child.poll() is None:
                try:
                    child.send_signal(signal.SIGINT)
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.terminate()
                    try:
                        child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait(timeout=5)
            else:
                child.wait(timeout=0)
        except ProcessLookupError:
            try:
                child.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                self._safe_record("child_stop_failed", reason=reason)
                return False
        except (OSError, subprocess.TimeoutExpired):
            self._safe_record("child_stop_failed", reason=reason)
            return False
        self._safe_record("child_stop", reason=reason, exit_code=child.returncode)
        return True

    def _safe_record(self, event, **fields):
        try:
            if HEALTH_LOG in self.files:
                self._record(event, **fields)
        except Exception:
            pass

    def _halt(self, reason):
        persisted = False
        try:
            self._validate_store()
            if self._marker_present(HALT_MARKER):
                persisted = True
            else:
                fd = os.open(HALT_MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                             0o600, dir_fd=self.directory_fd)
                with os.fdopen(fd, "wb") as stream:
                    # Do not serialize exception text or event payloads.
                    stream.write((json.dumps(dict(version=1, reason=reason, at=time.time(),
                                                  supervisor_pid=os.getpid())) + "\n").encode("utf-8"))
                    stream.flush()
                    os.fsync(stream.fileno())
                os.fsync(self.directory_fd)
                persisted = True
        except Exception:
            pass
        self._safe_record("halt", reason=reason)
        if not persisted:
            print("Receiver supervisor halted; private state requires operator inspection.", file=sys.stderr)

    def _monitor(self):
        while True:
            self._controls()
            self.tail.check()
            code = self.child.poll()
            if code is not None:
                # Include a fatal event written immediately before child exit.
                while True:
                    self._controls()
                    self.tail.check()
                    if self.tail.offset >= os.fstat(self.tail.fd).st_size:
                        break
                self.child.wait(timeout=0)
                self.child = None
                self._record("child_exit", exit_code=code)
                return code
            self.wait(self.poll_interval)

    def _backoff(self, delay):
        deadline = self.clock() + delay
        while self.clock() < deadline:
            self._controls()
            self.wait(min(self.poll_interval, deadline - self.clock()))
        self._controls(force_storage=True)

    def run(self):
        """Run once until stop/halt. No controlled return authorizes relinking."""
        previous_umask = os.umask(0o077)
        try:
            self._validate_store()
            lock = self._open_private(LOCK)
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 0
            self._open_private(HEALTH_LOG)
            self._record("start")
            self._controls(force_storage=True)
            events = self._open_private(EVENT_LOG)
            output = self._open_private(STDOUT_LOG)
            retries = 0
            while True:
                self._controls(force_storage=True)
                try:
                    env = receiver_environment(self.store)
                    with self._guarded_launch_context(env) as (guarded, pass_fds):
                        self._preflight()
                        # Separate an old partial record from this child's first event.
                        size = os.fstat(events.fileno()).st_size
                        if size and os.pread(events.fileno(), 1, size - 1) != b"\n":
                            events.write(b"\n")
                        self._controls(force_storage=True)
                        self.tail = EventTail(events)
                        launch_options = dict(env=env, stdin=subprocess.DEVNULL, stdout=output,
                                              stderr=events, close_fds=True)
                        if guarded:
                            launch_options["pass_fds"] = pass_fds
                        self.child = self.launch(receiver_command(self.store, self.wacli, guarded=guarded),
                                                 **launch_options)
                except (ValueError, subprocess.SubprocessError):
                    if self.settings is None or self.settings.guarded_csv_receiver is None:
                        raise
                    raise Halt("guarded_receiver_prevalidation_or_launch_failed") from None
                except OSError as exc:
                    if exc.errno in (errno.EACCES, errno.EPERM):
                        raise Halt("launch_permission_denied") from None
                    if exc.errno not in (errno.EAGAIN, errno.EINTR):
                        raise Halt("launch_failed") from None
                    code = None
                    cause = "transient_launch_failure"
                else:
                    self._record("child_start", child_pid=self.child.pid, attempt=retries + 1)
                    code = self._monitor()
                    if code in (0, -signal.SIGINT, -signal.SIGTERM, 130, 143):
                        self._record("stop", reason="child_deliberate_exit", exit_code=code)
                        return 0
                    if code in (2, 64, 77, 78, 126, 127):
                        raise Halt("child_configuration_or_permission")
                    if (self.settings is not None and self.settings.guarded_csv_receiver is not None
                            and self.settings.guarded_csv_receiver.text_approval_inbox is not None):
                        raise Halt("guarded_receiver_restart_requires_operator")
                    cause = "unexpected_child_exit"
                self._controls(force_storage=True)
                if retries >= len(self.retry_delays):
                    raise Halt("retry_budget_exhausted")
                delay = self.retry_delays[retries]
                retries += 1
                self._record("backoff", reason=cause, exit_code=code,
                             delay_seconds=delay, retry=retries)
                self._backoff(delay)
        except Stop as exc:
            if not self._stop_child(str(exc)):
                self._halt("child_shutdown_failed")
            self._safe_record("stop", reason=str(exc))
        except Halt as exc:
            self._halt(str(exc))
            self._stop_child(str(exc))
        except Exception:
            self._halt("supervisor_error")
            self._stop_child("supervisor_error")
        finally:
            try:
                if not self._stop_child("final_cleanup"):
                    self._halt("child_shutdown_failed")
            finally:
                for stream in self.files.values():
                    stream.close()
                self.files.clear()
                if self.directory_fd is not None:
                    os.close(self.directory_fd)
                    self.directory_fd = None
                os.umask(previous_umask)
        return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Supervise one configured local receiver.")
    parser.add_argument("--config", help="Path to the private agent configuration.")
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return 0
    try:
        supervisor = Supervisor(settings=load_config(args.config))
    except ConfigError:
        print("Receiver configuration unavailable or invalid.", file=sys.stderr)
        return 0
    previous = {}
    for sig in (signal.SIGINT, signal.SIGTERM):
        previous[sig] = signal.signal(sig, supervisor.request_stop)
    try:
        return supervisor.run()
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


if __name__ == "__main__":
    sys.exit(main())
