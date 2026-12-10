"""Offline supervisor contract tests; no real receiver or private store access."""
import errno
import fcntl
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from agent_config import ConfigError, Settings

from receiver_supervisor import Halt, Stop, StorageProbeError, Supervisor, store_usage


class Clock:
    def __init__(self):
        self.now = 0.0
        self.hook = lambda: None

    def __call__(self):
        return self.now

    def wait(self, seconds):
        self.now += seconds
        if self.now > 500:
            raise AssertionError("supervisor did not stop within test's time bound")
        self.hook()


class Child:
    def __init__(self, code=None, stubborn=False):
        self.returncode = code
        self.signals = []
        self.stubborn = stubborn
        self.reaped = False
        self.pid = 12345

    def poll(self):
        return self.returncode

    def send_signal(self, sig):
        self.signals.append(sig)
        if not self.stubborn:
            self.returncode = -sig

    def terminate(self):
        self.send_signal(signal.SIGTERM)

    def kill(self):
        self.signals.append(signal.SIGKILL)
        self.returncode = -signal.SIGKILL

    def wait(self, timeout=None):
        if self.returncode is None:
            raise subprocess.TimeoutExpired("fake child", timeout)
        self.reaped = True
        return self.returncode


class Probe:
    """Popen fixture: communicate timeout does not itself kill the process."""
    def __init__(self, result, clock):
        self.result = result
        self.clock = clock
        self.pid = 54321
        self.returncode = None
        self.stdout = io.StringIO()
        self.stderr = io.StringIO()
        self.killed = False
        self.reaped = False

    def communicate(self, timeout=None):
        if isinstance(self.result, subprocess.TimeoutExpired) and not self.killed:
            self.clock.now += timeout
            raise subprocess.TimeoutExpired("harmless fixture counter", timeout)
        self.returncode = -signal.SIGKILL if self.killed else self.result.returncode
        self.reaped = True
        if self.killed:
            return "", ""
        return self.result.stdout, self.result.stderr

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        if self.returncode is None:
            raise subprocess.TimeoutExpired("harmless fixture counter", timeout)
        self.reaped = True
        return self.returncode


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        # Captured Popen kwargs must never contain the executor's inherited
        # credentials, even when a future failing assertion prints a fixture.
        harmless_env = {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C",
                        "TMPDIR": tempfile.gettempdir(), "PYTHONDONTWRITEBYTECODE": "1",
                        "PYTHONNOUSERSITE": "1"}
        environment = patch.dict(os.environ, harmless_env, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Path(self.tmp.name) / "store"
        self.store.mkdir(mode=0o700)
        self.clock = Clock()
        self.children = []
        self.calls = []
        self.doctor_calls = 0
        self.codes = [0]
        self.usage_bytes = 0
        self.doctor_result = dict(authenticated=True, session_revoked=False, lock_held=False)

    def doctor(self):
        self.doctor_calls += 1
        return self.doctor_result

    def launch(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs, self.clock()))
        kwargs["stdout"].write(b"fake child stdout\n")
        child = Child(self.codes.pop(0))
        self.children.append(child)
        return child

    def supervisor(self, **overrides):
        options = dict(store=self.store, wacli="/example/bin/wacli", doctor=self.doctor, launch=self.launch,
                       usage=lambda: self.usage_bytes, clock=self.clock, wait=self.clock.wait)
        options.update(overrides)
        return Supervisor(**options)

    def halt(self):
        return json.loads((self.store / "RECEIVER-SUPERVISOR-HALTED.json").read_text())

    def events(self):
        return [json.loads(line) for line in
                (self.store / "receiver-supervisor.private.ndjson").read_text().splitlines()]

    def append_event(self, event, **fields):
        with (self.store / "sync-events.private.ndjson").open("a") as stream:
            stream.write(json.dumps(dict(event=event, **fields)) + "\n")

    def disk_result(self, code=0, kib=1024, error="", output=None):
        if output is None:
            output = "%s\t%s\n" % (kib, self.store)
        return subprocess.CompletedProcess(["/usr/bin/du"], code, stdout=output, stderr=error)

    def configured_settings(self, **changes):
        values = dict(store=self.store, wacli="/example/bin/wacli",
                      allowlist=self.store / "fixture-scope.json", allowlist_sha256="0" * 64,
                      monitoring_dir=self.store / "monitoring-private", acknowledgment_owner="fixture-operator")
        values.update(changes)
        return Settings(**values)

    def test_missing_config_fails_before_any_supervisor_startup(self):
        import receiver_supervisor as module
        with patch.object(module, "load_config", side_effect=ConfigError("private fixture diagnostic"), create=True), \
             patch.object(module, "Supervisor") as supervisor, \
             patch.object(sys, "argv", ["receiver_supervisor.py"]), \
             patch("sys.stderr", new_callable=io.StringIO) as error:
            module.main()
        self.assertEqual(supervisor.call_count, 0)
        self.assertNotIn("private fixture diagnostic", error.getvalue())

    def test_settings_select_executable_without_reading_allowlist_or_mutating_globals(self):
        self.codes = [0, 0]
        for executable in ("/example/first/wacli", "/example/second/wacli"):
            settings = self.configured_settings(wacli=executable)
            supervisor = Supervisor(settings=settings, doctor=self.doctor, launch=self.launch,
                                    usage=lambda: 0, clock=self.clock, wait=self.clock.wait)
            self.assertEqual(supervisor.run(), 0)
        self.assertEqual([call[0][0] for call in self.calls],
                         ["/example/first/wacli", "/example/second/wacli"])
        self.assertFalse(self.configured_settings().allowlist.exists())

    def test_configured_budget_is_enforced_before_launch(self):
        settings = self.configured_settings(storage_limit_bytes=4096)
        Supervisor(settings=settings, doctor=self.doctor, launch=self.launch, usage=lambda: 4096).run()
        self.assertEqual(len(self.calls), 0)
        self.assertEqual(self.halt()["reason"], "storage_limit")

    def test_uncapped_run_never_scans_storage(self):
        usage = Mock(side_effect=AssertionError("uncapped run must not scan"))
        supervisor = Supervisor(settings=self.configured_settings(storage_limit_bytes=None),
                                doctor=self.doctor, launch=self.launch, usage=usage,
                                clock=self.clock, wait=self.clock.wait)
        self.assertEqual(supervisor.run(), 0)
        self.assertEqual(len(self.calls), 1)
        usage.assert_not_called()

    def test_uncapped_run_retains_authentication_controls(self):
        usage = Mock(side_effect=AssertionError("uncapped run must not scan"))
        self.doctor_result["authenticated"] = False
        supervisor = Supervisor(settings=self.configured_settings(storage_limit_bytes=None),
                                doctor=self.doctor, launch=self.launch, usage=usage)
        supervisor.run()
        self.assertEqual(self.halt()["reason"], "authentication_required")
        self.assertEqual(self.calls, [])
        usage.assert_not_called()

    def test_explicit_receiver_inputs_reject_relative_paths_and_invalid_budgets(self):
        for changes in ({"store": "relative"}, {"wacli": "relative/wacli"},
                        {"storage_limit_bytes": 0}, {"storage_limit_bytes": True},
                        {"storage_limit_bytes": "4096"}):
            with self.subTest(changes=changes):
                options = dict(store=self.store, wacli="/example/bin/wacli", storage_limit_bytes=4096)
                options.update(changes)
                with self.assertRaises(ConfigError):
                    Supervisor(**options)

    def test_cli_explicit_config_overrides_environment_config(self):
        import receiver_supervisor as module
        explicit = Path(self.tmp.name) / "chosen.json"
        alternate = Path(self.tmp.name) / "alternate.json"
        settings = self.configured_settings(wacli="/example/chosen/wacli")
        with patch.dict(os.environ, {"WHATSAPP_AGENT_CONFIG": str(alternate)}), \
             patch.object(module, "load_config", return_value=settings, create=True) as load, \
             patch.object(module, "Supervisor") as supervisor, \
             patch.object(sys, "argv", ["receiver_supervisor.py", "--config", str(explicit)]):
            module.main()
        load.assert_called_once_with(str(explicit))
        self.assertIs(supervisor.call_args.kwargs["settings"], settings)

    def test_cli_loads_adjacent_runtime_config_without_current_directory_dependency(self):
        runtime = Path(self.tmp.name) / "runtime"
        runtime.mkdir()
        root = Path(__file__).resolve().parents[1]
        for name in ("receiver_supervisor.py", "agent_config.py"):
            (runtime / name).write_bytes((root / name).read_bytes())
        config = dict(store=str(self.store), wacli="/example/bin/wacli",
                      allowlist=str(self.store / "scope.json"), allowlist_sha256="0" * 64,
                      monitoring_dir=str(self.store / "monitoring-private"),
                      acknowledgment_owner="fixture-operator")
        (runtime / "agent-config.json").write_text(json.dumps(config))
        (self.store / "PAUSED-FOR-RESTART").touch(mode=0o600)
        result = subprocess.run([sys.executable, str(runtime / "receiver_supervisor.py")],
                                cwd=self.tmp.name, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, timeout=5)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(self.events()[-1]["reason"], "paused")

    def test_cli_missing_or_empty_config_has_no_store_fallback(self):
        import receiver_supervisor as module
        for value in (str(Path(self.tmp.name) / "missing.json"), ""):
            with self.subTest(value=bool(value)), \
                 patch.dict(os.environ, {"WHATSAPP_AGENT_CONFIG": value}), \
                 patch.object(module, "Supervisor") as supervisor, \
                 patch.object(sys, "argv", ["receiver_supervisor.py"]), \
                 patch("sys.stderr", new_callable=io.StringIO):
                self.assertEqual(module.main(), 0)
                self.assertEqual(supervisor.call_count, 0)

    def test_harness_excludes_inherited_credential_sentinel(self):
        with patch.dict(os.environ, {"TEST_INHERITED_CREDENTIAL_SENTINEL": "harmless-fixture"}):
            nested = SupervisorTests("test_normal_exit_starts_exact_one_receiver_and_reaps")
            nested.setUp()
            try:
                nested.supervisor().run()
                captured_env = nested.calls[0][1]["env"]
                self.assertFalse("TEST_INHERITED_CREDENTIAL_SENTINEL" in captured_env)
                self.assertEqual(captured_env["PATH"], "/usr/bin:/bin")
            finally:
                nested.doCleanups()

    def run_disk_fixtures(self, results, supervisor=None):
        from unittest.mock import patch
        pending = list(results)
        def probe(*args, **kwargs):
            result = pending.pop(0) if len(pending) > 1 else pending[0]
            if isinstance(result, Exception) and not isinstance(result, subprocess.TimeoutExpired):
                raise result
            return Probe(result, self.clock)
        with patch("receiver_supervisor.subprocess.Popen", side_effect=probe) as run:
            (supervisor or self.supervisor(usage=lambda: store_usage(self.store, clock=self.clock))).run()
        return run

    def test_disappearing_entry_recounts_completely_and_logs_safe_recovery(self):
        failure = self.disk_result(1, kib=1, error="du: %s/transient-private: No such file or directory\n" % self.store)
        run = self.run_disk_fixtures([failure, self.disk_result(kib=2048)])
        self.assertEqual(len(self.children), 1)
        self.assertGreaterEqual(run.call_count, 2)
        self.assertEqual([e["event"] for e in self.events() if e["event"].startswith("storage_probe_")],
                         ["storage_probe_retry", "storage_probe_recovered"])
        for event in self.events():
            if event["event"].startswith("storage_probe_"):
                self.assertEqual(event["reason"], "entry_disappeared")
                self.assertEqual(event["attempt"], 2)
        self.assertNotIn("transient-private", (self.store / "receiver-supervisor.private.ndjson").read_text())
        self.assertNotIn(str(self.store), (self.store / "receiver-supervisor.private.ndjson").read_text())
        self.assertEqual(run.call_args.kwargs["stderr"], subprocess.PIPE)
        self.assertEqual(run.call_args.kwargs["env"]["LC_ALL"], "C")

    def test_one_timeout_can_recover_after_a_complete_recount(self):
        timeout = subprocess.TimeoutExpired("fixture du", 30)
        self.run_disk_fixtures([timeout, self.disk_result(kib=2048)])
        self.assertEqual(len(self.children), 1)
        probes = [e for e in self.events() if e["event"] in
                  ("storage_probe_retry", "storage_probe_recovered")]
        self.assertEqual([(e["event"], e["reason"]) for e in probes],
                         [("storage_probe_retry", "timeout"),
                          ("storage_probe_recovered", "timeout")])

    def test_repeated_disappearing_entry_never_accepts_partial_total(self):
        failure = self.disk_result(1, kib=1, error="du: %s/transient: No such file or directory\n" % self.store)
        run = self.run_disk_fixtures([failure, failure])
        self.assertEqual(len(self.calls), 0)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(self.halt()["reason"], "storage_probe_entry_disappeared_repeated")
        self.assertNotIn("storage_probe_recovered", [e["event"] for e in self.events()])

    def test_disk_probe_permission_mixed_unknown_and_timeout_fail_closed(self):
        enoent = "du: %s/private-transient: No such file or directory\n" % self.store
        denied = "du: %s/private-restricted: Permission denied\n" % self.store
        cases = ((self.disk_result(1, error=denied), "storage_probe_permission_denied"),
                 (self.disk_result(1, error=denied, output=""), "storage_probe_permission_denied"),
                 (self.disk_result(1, error=enoent + denied), "storage_probe_mixed_errors"),
                 (self.disk_result(1, error="private credential diagnostic\n"), "storage_probe_unknown_error"),
                 (subprocess.TimeoutExpired("private credential command", 5, output="private output",
                                            stderr="private diagnostic"), "storage_probe_timeout"))
        for result, reason in cases:
            with self.subTest(reason=reason):
                run = self.run_disk_fixtures([result])
                self.assertEqual(len(self.calls), 0)
                self.assertEqual(run.call_count, 2 if reason == "storage_probe_timeout" else 1)
                self.assertEqual(self.halt()["reason"], reason)
                self.assertNotIn("private", self.halt()["reason"])
                health = (self.store / "receiver-supervisor.private.ndjson").read_text()
                self.assertNotIn("credential", health)
                self.assertNotIn("private-restricted", health)
                self.assertNotIn(str(self.store), health)
                (self.store / "RECEIVER-SUPERVISOR-HALTED.json").unlink()

    def test_disk_probe_invalid_output_and_success_with_stderr_fail_closed(self):
        cases = ((self.disk_result(kib=-1), "storage_probe_invalid_output"),
                 (self.disk_result(output="not a total\n"), "storage_probe_invalid_output"),
                 (self.disk_result(output=""), "storage_probe_invalid_output"),
                 (self.disk_result(output="1\t/wrong/private/store\n"), "storage_probe_invalid_output"),
                 (self.disk_result(output="1\t%s\n2\t%s\n" % (self.store, self.store)), "storage_probe_invalid_output"),
                 (self.disk_result(error="unexpected private warning\n"), "storage_probe_unknown_error"))
        for result, reason in cases:
            with self.subTest(result=result.stdout):
                run = self.run_disk_fixtures([result])
                self.assertEqual(len(self.calls), 0)
                self.assertEqual(run.call_count, 1)
                self.assertEqual(self.halt()["reason"], reason)
                (self.store / "RECEIVER-SUPERVISOR-HALTED.json").unlink()

    def test_recount_success_at_threshold_still_halts_persistently(self):
        failure = self.disk_result(1, kib=1, error="du: %s/transient: No such file or directory\n" % self.store)
        run = self.run_disk_fixtures([failure, self.disk_result(kib=5 * 1024**2)])
        self.assertEqual(len(self.calls), 0)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(self.halt()["reason"], "storage_limit")

    def test_stop_and_pause_cancel_disappearing_entry_retry(self):
        from unittest.mock import patch
        for pause in (False, True):
            with self.subTest(pause=pause):
                supervisor = self.supervisor(usage=lambda: store_usage(self.store))
                def probe(*args, **kwargs):
                    if pause:
                        (self.store / "PAUSED-FOR-RESTART").touch(mode=0o600)
                    else:
                        supervisor.request_stop()
                    return Probe(self.disk_result(1, error="du: %s/transient: No such file or directory\n" % self.store), self.clock)
                with patch("receiver_supervisor.subprocess.Popen", side_effect=probe) as run:
                    self.assertEqual(supervisor.run(), 0)
                self.assertEqual(run.call_count, 1)
                self.assertEqual(len(self.calls), 0)
                self.assertFalse((self.store / "RECEIVER-SUPERVISOR-HALTED.json").exists())
                if pause:
                    (self.store / "PAUSED-FOR-RESTART").unlink()

    def test_unknown_injected_storage_exception_stays_generic(self):
        def probe():
            raise RuntimeError("private credential and chat text")
        self.supervisor(usage=probe).run()
        self.assertEqual(len(self.calls), 0)
        self.assertEqual(self.halt()["reason"], "storage_check_failed")
        self.assertNotIn("private credential", (self.store / "receiver-supervisor.private.ndjson").read_text())

    def test_recount_failure_does_not_fall_back_to_the_partial_total(self):
        first = self.disk_result(1, kib=1, error="du: %s/transient: No such file or directory\n" % self.store)
        for second, reason in ((self.disk_result(1, error="du: %s/restricted: Operation not permitted\n" % self.store),
                                "storage_probe_permission_denied"),
                               (subprocess.TimeoutExpired("fixture du", 5), "storage_probe_timeout"),
                               (self.disk_result(kib=-1), "storage_probe_invalid_output")):
            with self.subTest(reason=reason):
                run = self.run_disk_fixtures([first, second])
                self.assertEqual(len(self.calls), 0)
                self.assertEqual(run.call_count, 2)
                self.assertEqual(self.halt()["reason"], reason)
                (self.store / "RECEIVER-SUPERVISOR-HALTED.json").unlink()

    def test_pause_during_successful_recount_still_prevents_launch(self):
        supervisor = self.supervisor(usage=lambda: store_usage(self.store))
        attempts = []
        def probe(*args, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                return Probe(self.disk_result(1, error="du: %s/transient: No such file or directory\n" % self.store), self.clock)
            (self.store / "PAUSED-FOR-RESTART").touch(mode=0o600)
            return Probe(self.disk_result(), self.clock)
        with patch("receiver_supervisor.subprocess.Popen", side_effect=probe):
            self.assertEqual(supervisor.run(), 0)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(len(self.calls), 0)
        self.assertFalse((self.store / "RECEIVER-SUPERVISOR-HALTED.json").exists())

    def test_real_temporary_store_probe_counts_successfully(self):
        (self.store / "harmless-test-data").write_bytes(b"x" * 8192)
        self.assertGreaterEqual(store_usage(self.store), 8192)

    def helper_probe_factory(self, seconds, helpers):
        original = subprocess.Popen
        def launch(argv, **kwargs):
            self.assertEqual(argv[0], "/usr/bin/du")
            self.assertFalse(kwargs.get("start_new_session", False))
            helper = original([sys.executable, "-c",
                               "import sys,time;time.sleep(%r);print('37\\t'+sys.argv[1])" % seconds,
                               str(self.store)], **kwargs)
            helpers.append(helper)
            return helper
        return launch

    def test_real_storage_helper_can_finish_after_old_five_second_deadline(self):
        helpers = []
        with patch("receiver_supervisor.subprocess.Popen", side_effect=self.helper_probe_factory(5.2, helpers)):
            self.assertEqual(store_usage(self.store), 37 * 1024)
        self.assertEqual(len(helpers), 1)
        self.assertEqual(helpers[0].poll(), 0)

    def test_probe_control_stop_is_preserved_instead_of_a_storage_error(self):
        def stopped_probe():
            raise Stop("signal")
        self.supervisor(usage=stopped_probe).run()
        self.assertFalse((self.store / "RECEIVER-SUPERVISOR-HALTED.json").exists())
        self.assertEqual(len(self.calls), 0)
        self.assertEqual(self.events()[-1]["reason"], "signal")

    def test_pause_during_probe_promptly_kills_and_reaps_only_owned_helper(self):
        helpers = []
        timers = []
        launch = self.helper_probe_factory(3, helpers)
        def pausing_launch(argv, **kwargs):
            helper = launch(argv, **kwargs)
            timer = threading.Timer(0.05, lambda: (self.store / "PAUSED-FOR-RESTART").touch(mode=0o600))
            timer.start()
            timers.append(timer)
            return helper
        started = time.monotonic()
        try:
            with patch("receiver_supervisor.subprocess.Popen", side_effect=pausing_launch):
                self.assertEqual(self.supervisor(usage=None, clock=None, wait=None).run(), 0)
            self.assertLess(time.monotonic() - started, 1.5)
            self.assertEqual(len(helpers), 1)
            self.assertIsNotNone(helpers[0].poll())
            self.assertEqual(len(self.calls), 0)
            self.assertFalse((self.store / "RECEIVER-SUPERVISOR-HALTED.json").exists())
        finally:
            for timer in timers:
                timer.cancel()
                timer.join()
            for helper in helpers:
                if helper.poll() is None:
                    helper.kill()
                    helper.communicate(timeout=2)

    def test_new_storage_deadline_still_halts_and_reaps_a_stalled_probe(self):
        helpers = []
        with patch("receiver_supervisor.STORAGE_PROBE_TIMEOUT", 0.1, create=True), \
             patch("receiver_supervisor.STORAGE_PROBE_SLICE", 0.02, create=True), \
             patch("receiver_supervisor.subprocess.Popen", side_effect=self.helper_probe_factory(3, helpers)):
            self.assertEqual(self.supervisor(usage=None, clock=None, wait=None).run(), 0)
        self.assertEqual(len(helpers), 2)
        self.assertTrue(all(helper.poll() is not None for helper in helpers))
        self.assertEqual(len(self.calls), 0)
        self.assertEqual(self.halt()["reason"], "storage_probe_timeout")

    def test_slow_probe_logs_only_elapsed_and_owned_pid_once_then_completion(self):
        helpers = []
        launch = self.helper_probe_factory(0.15, helpers)
        with patch("receiver_supervisor.STORAGE_PROBE_SLOW_AFTER", 0.05, create=True), \
             patch("receiver_supervisor.STORAGE_PROBE_SLICE", 0.02, create=True), \
             patch("receiver_supervisor.subprocess.Popen", side_effect=launch):
            self.supervisor(usage=None, clock=None, wait=None).run()
        first_pid = helpers[0].pid
        probe_events = [e for e in self.events() if e.get("probe_pid") == first_pid]
        self.assertEqual([e["event"] for e in probe_events],
                         ["storage_probe_slow", "storage_probe_finished", "storage_probe_complete"])
        for event in probe_events:
            self.assertEqual(set(event), {"event", "at", "supervisor_pid", "probe_pid", "elapsed_seconds"})
            self.assertGreaterEqual(event["elapsed_seconds"], 0.05)
        self.assertNotIn(str(self.store), (self.store / "receiver-supervisor.private.ndjson").read_text())

    def test_fast_successful_probes_also_record_complete_count_latency(self):
        probes = []
        def launch(*args, **kwargs):
            probe = Probe(self.disk_result(), self.clock)
            probes.append(probe)
            return probe
        with patch("receiver_supervisor.subprocess.Popen", side_effect=launch):
            self.supervisor(usage=None).run()
        complete = [event for event in self.events() if event["event"] == "storage_probe_complete"]
        self.assertGreater(len(complete), 0)
        self.assertEqual(len(complete), len(probes))
        self.assertTrue(all(event["elapsed_seconds"] == 0 for event in complete))

    def test_probe_control_exceptions_survive_owned_helper_cleanup_unchanged(self):
        for control in (Stop("signal"), Halt("store_security")):
            with self.subTest(control=type(control).__name__):
                helpers = []
                def check():
                    if helpers:
                        raise control
                with self.assertRaises(type(control)) as raised:
                    store_usage(self.store, check=check, launch=self.helper_probe_factory(3, helpers))
                self.assertIs(raised.exception, control)
                self.assertEqual(len(helpers), 1)
                self.assertIsNotNone(helpers[0].poll())

    def exited_probe_factory(self, result, probes):
        def launch(*args, **kwargs):
            probe = Probe(result, self.clock)
            probe.returncode = result.returncode
            probes.append(probe)
            self.clock.now += 31
            return probe
        return launch

    def test_exited_real_helper_is_drained_after_parent_clock_jumps_past_deadline(self):
        helpers = []
        notes = []
        launch = self.helper_probe_factory(0, helpers)
        def resumed_parent(*args, **kwargs):
            helper = launch(*args, **kwargs)
            helper.wait(timeout=2)  # Exited, with complete output still in pipes.
            self.clock.now += 31
            return helper
        used = store_usage(self.store, launch=resumed_parent, clock=self.clock,
                           record=lambda event, **fields: notes.append(dict(event=event, **fields)))
        self.assertEqual(used, 37 * 1024)
        self.assertEqual(helpers[0].returncode, 0)
        deadline = [note for note in notes if note["event"] == "storage_probe_deadline"]
        self.assertEqual(len(deadline), 1)
        self.assertEqual(deadline[0]["outcome"], "exited_drained")
        self.assertEqual(set(deadline[0]), {"event", "outcome", "probe_pid", "elapsed_seconds"})

    def test_exited_deadline_count_at_five_gib_still_halts_before_receiver_launch(self):
        probes = []
        result = self.disk_result(kib=5 * 1024**2)
        with patch("receiver_supervisor.subprocess.Popen", side_effect=self.exited_probe_factory(result, probes)):
            self.supervisor(usage=None).run()
        self.assertEqual(self.halt()["reason"], "storage_limit")
        self.assertEqual(len(self.calls), 0)
        self.assertFalse(probes[0].killed)
        self.assertTrue(probes[0].reaped)

    def test_exited_deadline_results_still_require_valid_full_success(self):
        cases = ((self.disk_result(kib=-1), "storage_probe_invalid_output"),
                 (self.disk_result(1, error="du: %s/fixture: Permission denied\n" % self.store),
                  "storage_probe_permission_denied"),
                 (self.disk_result(1, error="du: unknown harmless fixture diagnostic\n"),
                  "storage_probe_unknown_error"),
                 (self.disk_result(77), "storage_probe_unknown_error"))
        for result, reason in cases:
            with self.subTest(reason=reason):
                probes = []
                with self.assertRaises(StorageProbeError) as raised:
                    store_usage(self.store, launch=self.exited_probe_factory(result, probes), clock=self.clock)
                self.assertEqual(raised.exception.reason, reason)
                self.assertFalse(probes[0].killed)
                self.assertTrue(probes[0].reaped)

    def test_exited_deadline_without_eof_gets_only_one_bounded_drain(self):
        class MissingEOF(Probe):
            def communicate(self, timeout=None):
                self.waits.append(timeout)
                self.clock.now += timeout
                raise subprocess.TimeoutExpired("harmless pipe fixture", timeout,
                                                output="1\t%s\n" % self.store_path)
        probe = MissingEOF(self.disk_result(), self.clock)
        probe.returncode = 0
        probe.waits = []
        probe.store_path = self.store
        notes = []
        def launch(*args, **kwargs):
            self.clock.now += 31
            return probe
        with self.assertRaises(StorageProbeError) as raised:
            store_usage(self.store, launch=launch, clock=self.clock,
                        record=lambda event, **fields: notes.append(dict(event=event, **fields)))
        self.assertEqual(raised.exception.reason, "storage_probe_timeout")
        self.assertEqual(probe.waits, [0.5, 1])  # One drain, then bounded cleanup.
        self.assertFalse(probe.killed)
        self.assertTrue(probe.reaped)
        self.assertEqual([note["outcome"] for note in notes if note["event"] == "storage_probe_deadline"],
                         ["exited_incomplete"])

    def test_running_probe_at_expired_deadline_still_times_out_and_is_reaped(self):
        probe = Probe(subprocess.TimeoutExpired("harmless running fixture", 30), self.clock)
        notes = []
        def launch(*args, **kwargs):
            self.clock.now += 31
            return probe
        with self.assertRaises(StorageProbeError) as raised:
            store_usage(self.store, launch=launch, clock=self.clock,
                        record=lambda event, **fields: notes.append(dict(event=event, **fields)))
        self.assertEqual(raised.exception.reason, "storage_probe_timeout")
        self.assertTrue(probe.killed)
        self.assertTrue(probe.reaped)
        self.assertEqual([note["outcome"] for note in notes if note["event"] == "storage_probe_deadline"],
                         ["still_running"])

    def test_stop_and_halt_win_before_and_after_expired_probe_drain(self):
        for control in (Stop("signal"), Halt("store_security")):
            for check_number in (2, 3):
                with self.subTest(control=type(control).__name__, check_number=check_number):
                    probes = []
                    checks = []
                    def check():
                        checks.append(1)
                        if len(checks) == check_number:
                            raise control
                    with self.assertRaises(type(control)) as raised:
                        store_usage(self.store, launch=self.exited_probe_factory(self.disk_result(), probes),
                                    clock=self.clock, check=check)
                    self.assertIs(raised.exception, control)
                    self.assertFalse(probes[0].killed)
                    self.assertTrue(probes[0].reaped)

    def test_os_probe_permission_denial_halts_without_raw_diagnostics(self):
        with patch("receiver_supervisor.subprocess.Popen",
                   side_effect=PermissionError(errno.EACCES, "private credential path")) as launch:
            self.supervisor(usage=None).run()
        self.assertEqual(launch.call_count, 1)
        self.assertEqual(len(self.calls), 0)
        self.assertEqual(self.halt()["reason"], "storage_probe_permission_denied")
        self.assertNotIn("private credential path", (self.store / "receiver-supervisor.private.ndjson").read_text())

    def test_real_wrapper_sigterm_during_probe_kills_and_reaps_counter(self):
        script = """
import pathlib, subprocess, sys
import receiver_supervisor as module
store = pathlib.Path(sys.argv[1])
original_supervisor = module.Supervisor
original_popen = subprocess.Popen
def launch_probe(argv, **kwargs):
    assert argv[0] == '/usr/bin/du'
    probe = original_popen([sys.executable, '-c', 'import time;time.sleep(30)'], **kwargs)
    (store / 'test-probe.pid').write_text(str(probe.pid))
    return probe
def forbidden_receiver(*args, **kwargs):
    raise AssertionError('receiver must not start during cancelled probe')
module.subprocess.Popen = launch_probe
module.load_config = lambda path=None: None
module.Supervisor = lambda **ignored: original_supervisor(store=store, wacli='/example/bin/wacli',
    doctor=lambda: dict(authenticated=True, session_revoked=False, lock_held=False),
    launch=forbidden_receiver)
sys.argv = [sys.argv[0]]
sys.exit(module.main())
"""
        wrapper = subprocess.Popen([sys.executable, "-c", script, str(self.store)],
                                   cwd=str(Path(__file__).resolve().parents[1]), start_new_session=True,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            ready = self.store / "test-probe.pid"
            deadline = time.monotonic() + 5
            while not ready.exists() and wrapper.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(ready.exists(), "fake disk counter did not start")
            probe_pid = int(ready.read_text())
            started = time.monotonic()
            wrapper.terminate()
            self.assertEqual(wrapper.wait(timeout=4), 0)
            self.assertLess(time.monotonic() - started, 3)
            with self.assertRaises(ProcessLookupError):
                os.kill(probe_pid, 0)
            self.assertFalse((self.store / "RECEIVER-SUPERVISOR-HALTED.json").exists())
        finally:
            try:
                os.killpg(wrapper.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            wrapper.wait(timeout=5)

    def test_normal_exit_starts_exact_one_receiver_and_reaps(self):
        self.assertEqual(self.supervisor().run(), 0)
        self.assertEqual(len(self.children), 1)
        self.assertTrue(self.children[0].reaped)
        self.assertFalse((self.store / "RECEIVER-SUPERVISOR-HALTED.json").exists())
        self.assertIn("child_exit", [e["event"] for e in self.events()])

    def test_exact_argv_environment_and_private_output(self):
        dirty = {key: "unexpected" for key in (
            "WACLI_READONLY", "WACLI_ACCOUNT", "WACLI_EVENTS", "WACLI_SYNC_MAX_MESSAGES",
            "WACLI_SYNC_MAX_DB_SIZE")}
        from unittest.mock import patch
        with patch.dict(os.environ, dirty):
            self.supervisor().run()
        argv, options, _ = self.calls[0]
        self.assertEqual(argv, ["/example/bin/wacli", "--events", "--store", str(self.store),
                               "sync", "--follow", "--download-media", "--presence-mode", "normal",
                               "--max-messages", "0", "--max-reconnect", "0", "--stale-threshold", "2m"])
        self.assertEqual(options["env"]["WACLI_STORE_DIR"], str(self.store))
        self.assertFalse(set(dirty).intersection(options["env"]))
        self.assertEqual(options["stdin"], subprocess.DEVNULL)
        self.assertIsNot(options["stdout"], sys.stdout)
        self.assertIsNot(options["stderr"], sys.stderr)
        self.assertEqual((self.store / "receiver-stdout.private.log").read_text(), "fake child stdout\n")
        self.assertFalse(options.get("start_new_session", False))
        self.assertTrue(options["close_fds"])
        for name in ("receiver-supervisor.lock", "receiver-supervisor.private.ndjson",
                     "receiver-stdout.private.log", "sync-events.private.ndjson"):
            self.assertEqual((self.store / name).stat().st_mode & 0o777, 0o600)

    def test_duplicate_supervisor_never_checks_doctor_or_launches(self):
        lock = self.store / "receiver-supervisor.lock"
        with lock.open("w") as stream:
            lock.chmod(0o600)
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.supervisor().run(), 0)
        self.assertEqual(len(self.calls), 0)
        self.assertEqual(self.doctor_calls, 0)

    def test_concurrent_second_run_cannot_launch_while_first_is_running(self):
        self.codes = [None]
        first = self.supervisor()

        def during_wait():
            second = self.supervisor()
            self.assertEqual(second.run(), 0)
            first.request_stop()

        self.clock.hook = during_wait
        first.run()
        self.assertEqual(len(self.children), 1)
        self.assertEqual(self.doctor_calls, 1)

    def test_existing_pause_and_halt_markers_block_launch(self):
        for marker in ("PAUSED-FOR-RESTART", "RECEIVER-SUPERVISOR-HALTED.json"):
            with self.subTest(marker=marker):
                path = self.store / marker
                path.touch(mode=0o600)
                self.assertEqual(self.supervisor().run(), 0)
                self.assertEqual(len(self.calls), 0)
                self.assertEqual(self.doctor_calls, 0)
                path.unlink()

    def test_pause_during_running_stops_child_without_retry(self):
        self.codes = [None]
        self.clock.hook = lambda: (self.store / "PAUSED-FOR-RESTART").touch(mode=0o600)
        self.supervisor().run()
        self.assertEqual(len(self.children), 1)
        self.assertEqual(self.children[0].signals, [signal.SIGINT])
        self.assertTrue(self.children[0].reaped)

    def test_deliberate_stop_is_graceful_and_bounded_even_for_stubborn_child(self):
        child = Child(stubborn=True)
        supervisor = self.supervisor(launch=lambda *a, **k: child)
        self.clock.hook = supervisor.request_stop
        self.assertEqual(supervisor.run(), 0)
        self.assertEqual(child.signals, [signal.SIGINT, signal.SIGTERM, signal.SIGKILL])
        self.assertTrue(child.reaped)
        self.assertFalse((self.store / "RECEIVER-SUPERVISOR-HALTED.json").exists())

    def test_child_interrupt_or_term_exit_never_retries(self):
        for code in (0, -signal.SIGINT, -signal.SIGTERM, 130, 143):
            with self.subTest(code=code):
                self.codes = [code]
                previous = len(self.children)
                self.supervisor().run()
                self.assertEqual(len(self.children), previous + 1)

    def test_auth_revocation_lock_and_incomplete_doctor_halt_without_child(self):
        for change in ({"authenticated": False}, {"session_revoked": True},
                       {"lock_held": True}, {"session_revoked": None}):
            with self.subTest(change=change):
                self.doctor_result = dict(authenticated=True, session_revoked=False, lock_held=False)
                self.doctor_result.update(change)
                self.supervisor().run()
                self.assertEqual(len(self.calls), 0)
                self.assertTrue(self.halt()["reason"])
                (self.store / "RECEIVER-SUPERVISOR-HALTED.json").unlink()

    def test_doctor_error_is_never_retried_or_logged_verbatim(self):
        def broken():
            raise RuntimeError("secret identity and chat data must not be logged")
        self.supervisor(doctor=broken).run()
        self.assertEqual(len(self.calls), 0)
        self.assertEqual(self.halt()["reason"], "doctor_failed")
        self.assertNotIn("secret identity", (self.store / "receiver-supervisor.private.ndjson").read_text())

    def test_doctor_is_rechecked_and_new_pause_prevents_launch(self):
        def pausing_doctor():
            (self.store / "PAUSED-FOR-RESTART").touch(mode=0o600)
            return self.doctor_result
        self.supervisor(doctor=pausing_doctor).run()
        self.assertEqual(len(self.calls), 0)

    def test_prelaunch_storage_guard_is_persistent_even_if_usage_later_falls(self):
        self.usage_bytes = 5 * 1024**3
        self.supervisor().run()
        self.assertEqual(self.halt()["reason"], "storage_limit")
        self.usage_bytes = 0
        self.supervisor().run()
        self.assertEqual(len(self.calls), 0)

    def test_runtime_storage_guard_stops_receiver_at_ten_second_sample(self):
        self.codes = [None]
        self.clock.hook = lambda: setattr(self, "usage_bytes", 5 * 1024**3)
        self.supervisor().run()
        self.assertLessEqual(self.clock(), 10)
        self.assertEqual(self.halt()["reason"], "storage_limit")
        self.assertEqual(self.children[0].signals, [signal.SIGINT])

    def test_retry_guard_checks_storage_and_cannot_bypass_after_backoff(self):
        self.codes = [1]
        self.clock.hook = lambda: setattr(self, "usage_bytes", 5 * 1024**3)
        self.supervisor().run()
        self.assertEqual(len(self.children), 1)
        self.assertEqual(self.halt()["reason"], "storage_limit")

    def test_long_backoff_samples_storage_every_ten_seconds(self):
        self.codes = [1]
        self.clock.hook = lambda: setattr(self, "usage_bytes", 5 * 1024**3)
        self.supervisor(retry_delays=(60,)).run()
        self.assertLessEqual(self.clock(), 10)
        self.assertEqual(len(self.children), 1)
        self.assertEqual(self.halt()["reason"], "storage_limit")

    def test_bounded_exponential_retries_then_persistent_halt(self):
        self.codes = [1] * 6
        self.supervisor().run()
        self.assertEqual([call[2] for call in self.calls], [0, 5, 15, 35, 75, 135])
        self.assertEqual(self.doctor_calls, 6)
        self.assertEqual(self.halt()["reason"], "retry_budget_exhausted")
        self.assertTrue(all(child.reaped for child in self.children))
        self.assertEqual([e["delay_seconds"] for e in self.events() if e["event"] == "backoff"],
                         [5, 10, 20, 40, 60])

    def test_stop_or_pause_cancels_backoff(self):
        for pause in (True, False):
            with self.subTest(pause=pause):
                self.codes = [1]
                previous = len(self.children)
                supervisor = self.supervisor()
                self.clock.hook = (lambda: (self.store / "PAUSED-FOR-RESTART").touch(mode=0o600)) if pause else supervisor.request_stop
                supervisor.run()
                self.assertEqual(len(self.children), previous + 1)
                self.assertFalse((self.store / "RECEIVER-SUPERVISOR-HALTED.json").exists())
                if pause:
                    (self.store / "PAUSED-FOR-RESTART").unlink()

    def test_spawn_permission_denial_halts_without_backoff(self):
        attempts = []
        def denied(*args, **kwargs):
            attempts.append(1)
            raise PermissionError(errno.EACCES, "private path")
        self.supervisor(launch=denied).run()
        self.assertEqual(attempts, [1])
        self.assertEqual(self.clock(), 0)
        self.assertEqual(self.halt()["reason"], "launch_permission_denied")

    def test_historical_fatal_events_are_ignored(self):
        self.append_event("logged_out")
        (self.store / "sync-events.private.ndjson").chmod(0o600)
        self.supervisor().run()
        self.assertEqual(len(self.children), 1)
        self.assertFalse((self.store / "RECEIVER-SUPERVISOR-HALTED.json").exists())

    def test_new_fatal_and_denied_events_stop_and_halt_without_retry(self):
        for event in ("logged_out", "temporary_ban", "stream_replaced", "client_outdated",
                      "session_revoked", "permission_denied", "policy_denied"):
            with self.subTest(event=event):
                self.codes = [None]
                previous = len(self.children)
                self.clock.hook = lambda event=event: self.append_event(event, message="private data")
                self.supervisor().run()
                self.assertEqual(len(self.children), previous + 1)
                self.assertTrue(self.halt()["reason"].startswith("fatal_event_"))
                self.assertEqual(self.children[-1].signals, [signal.SIGINT])
                self.assertNotIn("private data", (self.store / "receiver-supervisor.private.ndjson").read_text())
                (self.store / "RECEIVER-SUPERVISOR-HALTED.json").unlink()

    def test_fatal_written_just_before_failed_exit_overrides_retry(self):
        def fatal_launch(argv, **kwargs):
            child = self.launch(argv, **kwargs)
            kwargs["stderr"].write(b'{"event":"logged_out"}\n')
            return child
        self.codes = [1]
        self.supervisor(launch=fatal_launch).run()
        self.assertEqual(len(self.children), 1)
        self.assertEqual(self.halt()["reason"], "fatal_event_logged_out")

    def test_nested_fatal_reason_and_errno_on_connection_events_halt(self):
        for detail in ({"reason": "logged_out"}, {"code": "EPERM"}, {"code": "EACCES"}):
            with self.subTest(detail=detail):
                self.codes = [None]
                self.clock.hook = lambda detail=detail: self.append_event("connect_failure", data=detail)
                previous = len(self.children)
                self.supervisor().run()
                self.assertEqual(len(self.children), previous + 1)
                self.assertTrue(self.halt()["reason"].startswith("fatal_event_"))
                (self.store / "RECEIVER-SUPERVISOR-HALTED.json").unlink()

    def test_safety_halt_is_persisted_even_if_child_cannot_be_reaped(self):
        class Unreapable(Child):
            def kill(self):
                self.signals.append(signal.SIGKILL)

        child = Unreapable(stubborn=True)
        self.clock.hook = lambda: setattr(self, "usage_bytes", 5 * 1024**3)
        self.assertEqual(self.supervisor(launch=lambda *a, **k: child).run(), 0)
        self.assertEqual(self.halt()["reason"], "storage_limit")
        self.assertEqual(child.signals, [signal.SIGINT, signal.SIGTERM, signal.SIGKILL])
        self.assertIn("child_stop_failed", [event["event"] for event in self.events()])

    def test_fatal_after_large_final_event_burst_is_not_lost(self):
        def fatal_launch(argv, **kwargs):
            child = self.launch(argv, **kwargs)
            kwargs["stderr"].write(b"\n" * (600 * 1024) + b'{"event":"logged_out"}\n')
            return child
        self.codes = [1]
        self.supervisor(launch=fatal_launch).run()
        self.assertEqual(len(self.children), 1)
        self.assertEqual(self.halt()["reason"], "fatal_event_logged_out")

    def test_malformed_entries_are_ignored_but_new_partial_fatal_is_completed(self):
        self.codes = [None]
        ticks = []
        def append_parts():
            ticks.append(1)
            with (self.store / "sync-events.private.ndjson").open("ab") as stream:
                if len(ticks) == 1:
                    stream.write(b'{"event":[]}\nnot json\n{"event":"logged_')
                else:
                    stream.write(b'out"}\n')
        self.clock.hook = append_parts
        self.supervisor().run()
        self.assertEqual(self.halt()["reason"], "fatal_event_logged_out")

    def test_event_truncation_halts_without_replaying_history(self):
        self.append_event("connected", detail="x" * 100)
        (self.store / "sync-events.private.ndjson").chmod(0o600)
        self.codes = [None]
        self.clock.hook = lambda: (self.store / "sync-events.private.ndjson").write_text("")
        self.supervisor().run()
        self.assertEqual(self.halt()["reason"], "event_log_truncated")
        self.assertEqual(self.children[0].signals, [signal.SIGINT])

    def test_event_rotation_halts_without_acting_on_replacement_history(self):
        self.codes = [None]
        def rotate():
            path = self.store / "sync-events.private.ndjson"
            path.rename(self.store / "old-events")
            path.write_text('{"event":"logged_out"}\n')
            path.chmod(0o600)
        self.clock.hook = rotate
        self.supervisor().run()
        self.assertEqual(self.halt()["reason"], "private_file_replaced")
        self.assertEqual(self.children[0].signals, [signal.SIGINT])

    def test_old_partial_record_cannot_swallow_new_child_fatal(self):
        path = self.store / "sync-events.private.ndjson"
        path.write_bytes(b'{"event":"historical_partial')
        path.chmod(0o600)
        self.codes = [None]
        self.clock.hook = lambda: self.append_event("logged_out")
        self.supervisor().run()
        self.assertEqual(self.halt()["reason"], "fatal_event_logged_out")

    def test_readonly_doctor_uses_fixed_local_store_and_private_env(self):
        from unittest.mock import patch
        from receiver_supervisor import readonly_doctor
        result = subprocess.CompletedProcess([], 0, stdout=json.dumps({"data": self.doctor_result}))
        with patch("receiver_supervisor.subprocess.run", return_value=result) as run:
            self.assertEqual(readonly_doctor(self.store, "/example/bin/wacli"), self.doctor_result)
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["/example/bin/wacli", "--store", str(self.store),
                                  "--read-only", "--json", "doctor"])
        self.assertEqual(kwargs["env"]["WACLI_READONLY"], "1")
        self.assertEqual(kwargs["env"]["WACLI_STORE_DIR"], str(self.store))
        self.assertNotIn("WACLI_ACCOUNT", kwargs["env"])
        self.assertNotIn("WACLI_EVENTS", kwargs["env"])
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)

    def test_security_failures_do_not_follow_symlinks_or_launch(self):
        outside = Path(self.tmp.name) / "outside"
        outside.write_text("must remain unchanged")
        for name in ("receiver-supervisor.lock", "receiver-supervisor.private.ndjson",
                     "receiver-stdout.private.log", "sync-events.private.ndjson"):
            with self.subTest(name=name):
                path = self.store / name
                if path.exists():
                    path.unlink()
                path.symlink_to(outside)
                self.supervisor().run()
                self.assertEqual(len(self.calls), 0)
                self.assertEqual(outside.read_text(), "must remain unchanged")
                path.unlink()
                halt = self.store / "RECEIVER-SUPERVISOR-HALTED.json"
                if halt.exists():
                    halt.unlink()

    def test_store_mode_and_symlink_fail_closed(self):
        self.store.chmod(0o755)
        self.supervisor().run()
        self.assertEqual(len(self.calls), 0)
        self.store.chmod(0o700)
        alias = Path(self.tmp.name) / "alias"
        alias.symlink_to(self.store, target_is_directory=True)
        self.supervisor(store=alias).run()
        self.assertEqual(len(self.calls), 0)

    def test_foreign_store_owner_fails_before_doctor(self):
        from unittest.mock import patch
        actual_uid = os.getuid()
        with patch("receiver_supervisor.os.getuid", return_value=actual_uid + 1):
            self.supervisor().run()
        self.assertEqual(self.doctor_calls, 0)
        self.assertEqual(len(self.calls), 0)

    def test_unsafe_file_mode_and_hardlink_are_never_written_or_launched(self):
        outside = Path(self.tmp.name) / "outside"
        outside.write_text("preserve")
        outside.chmod(0o600)
        path = self.store / "receiver-stdout.private.log"
        path.write_text("private old output")
        path.chmod(0o644)
        self.supervisor().run()
        self.assertEqual(len(self.calls), 0)
        self.assertEqual(path.read_text(), "private old output")
        (self.store / "RECEIVER-SUPERVISOR-HALTED.json").unlink()
        path.unlink()
        os.link(outside, path)
        self.supervisor().run()
        self.assertEqual(len(self.calls), 0)
        self.assertEqual(outside.read_text(), "preserve")

    def test_runtime_security_failure_stops_receiver_without_retry(self):
        self.codes = [None]
        self.clock.hook = lambda: (self.store / "receiver-stdout.private.log").chmod(0o644)
        self.supervisor().run()
        self.assertEqual(self.halt()["reason"], "private_file_security")
        self.assertEqual(len(self.children), 1)
        self.assertEqual(self.children[0].signals, [signal.SIGINT])

    def test_authentication_loss_during_backoff_prevents_second_receiver(self):
        self.codes = [1]
        self.clock.hook = lambda: self.doctor_result.update(authenticated=False)
        self.supervisor().run()
        self.assertEqual(len(self.children), 1)
        self.assertEqual(self.doctor_calls, 2)
        self.assertEqual(self.halt()["reason"], "authentication_required")

    def test_process_disappearing_during_termination_is_reaped(self):
        class RacedChild(Child):
            def terminate(self):
                self.returncode = 0
                raise ProcessLookupError("fake process already exited")
        child = RacedChild(stubborn=True)
        supervisor = self.supervisor(launch=lambda *a, **k: child)
        self.clock.hook = supervisor.request_stop
        self.assertEqual(supervisor.run(), 0)
        self.assertTrue(child.reaped)
        self.assertFalse((self.store / "RECEIVER-SUPERVISOR-HALTED.json").exists())

    def test_real_wrapper_sigterm_stops_and_reaps_its_fake_child(self):
        # Only this disposable test wrapper gets its own session, permitting a
        # guaranteed test-only cleanup. The receiver child inherits its group.
        script = """
import pathlib, subprocess, sys
import receiver_supervisor as module
store = pathlib.Path(sys.argv[1])
original = module.Supervisor
def launch(argv, **kwargs):
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], **kwargs)
    (store / 'test-child.pid').write_text(str(child.pid))
    return child
module.load_config = lambda path=None: None
module.Supervisor = lambda **ignored: original(store=store, wacli='/example/bin/wacli',
    doctor=lambda: dict(authenticated=True, session_revoked=False, lock_held=False),
    usage=lambda: 0, launch=launch, poll_interval=0.01)
sys.argv = [sys.argv[0]]
sys.exit(module.main())
"""
        wrapper = subprocess.Popen([sys.executable, "-c", script, str(self.store)],
                                   cwd=str(Path(__file__).resolve().parents[1]), start_new_session=True,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            ready = self.store / "test-child.pid"
            deadline = time.monotonic() + 5
            while not ready.exists() and wrapper.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(ready.exists(), "fake receiver did not start")
            child_pid = int(ready.read_text())
            wrapper.terminate()
            self.assertEqual(wrapper.wait(timeout=5), 0)
            with self.assertRaises(ProcessLookupError):
                os.kill(child_pid, 0)
            self.assertFalse((self.store / "RECEIVER-SUPERVISOR-HALTED.json").exists())
            self.assertIn("child_stop", [event["event"] for event in self.events()])
        finally:
            try:
                os.killpg(wrapper.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            wrapper.wait(timeout=5)

    def test_real_child_failure_recovers_and_private_output_stays_local(self):
        launches = []
        def real_launch(argv, **kwargs):
            code = 75 if not launches else 0
            launches.append(code)
            return subprocess.Popen([sys.executable, "-c",
                "import sys; print('child private stdout'); sys.exit(%d)" % code], **kwargs)
        supervisor = self.supervisor(launch=real_launch, clock=None, wait=None,
                                     poll_interval=0.01, retry_delays=(0.01,))
        self.assertEqual(supervisor.run(), 0)
        self.assertEqual(launches, [75, 0])
        self.assertEqual((self.store / "receiver-stdout.private.log").read_text().count("child private stdout"), 2)
        self.assertEqual(self.doctor_calls, 2)


if __name__ == "__main__":
    unittest.main()
