"""exO: plugin-scenarios must not isolate the claude config dir.

On macOS the claude login is tied to the default config dir, so an
isolated temp CLAUDE_CONFIG_DIR has no credential and every turn
failed with "Not logged in" / api_error no_credential. The decided
fix: never set CLAUDE_CONFIG_DIR; pass --setting-sources
project,local to every plugin-scenarios claude invocation (user
settings -- where the owner's installed Wand plugin is enabled --
are excluded, so only the --plugin-dir checkout copy loads).

Each turn is precondition-checked via the helper CLI
`check-precondition <transcript> <checkout>`: exit 0 only when the
init event shows exactly one Wand plugin whose source ends with
"@inline" and whose path is the checkout, and the turn had no auth
error ("Not logged in" result / api_error no_credential). Otherwise
exit 1 printing "PRECONDITION FAILED: <reason>" so the run aborts
loudly instead of reporting per-scenario FAILs.

Written first (strict TDD): these tests exercise the public CLI and
the shipped script/docs text, so against the pre-fix tree they fail
on behavioural assertions (unknown subcommand / missing flag), not
on import errors. Stdlib only, Python 3.9, no claude, no real
config/store/socket.
"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HELPER = ROOT / "tests" / "e2e2" / "e2e2_helper.py"
PY = "/usr/bin/python3" if Path("/usr/bin/python3").exists() \
    else sys.executable
CHECKOUT = str(ROOT)


def _read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def _init(plugins):
    return {"type": "system", "subtype": "init", "plugins": plugins,
            "tools": ["mcp__plugin_wand-whatsapp-agent_whatsapp-read__"
                      "prepare_message"],
            "mcp_servers": [{"name":
                             "plugin:wand-whatsapp-agent:whatsapp-read",
                             "status": "connected", "source": "plugin"}]}


GOOD_PLUGINS = [
    {"name": "wand-whatsapp-agent", "path": CHECKOUT,
     "source": "wand-whatsapp-agent@inline", "version": "0.4.0"},
    {"name": "cc-plugin-verbs", "path": "builtin",
     "source": "cc-plugin-verbs@builtin"},
]
GOOD_RESULT = {"type": "result", "subtype": "success",
               "result": "done", "is_error": False}


def _cli(events):
    """Run helper check-precondition on a canned transcript.

    Returns (exit_code, combined_output)."""
    import json as _json
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        path = Path(td) / "scen-X1.jsonl"
        path.write_text("".join(_json.dumps(e) + "\n" for e in events),
                        encoding="utf-8")
        proc = subprocess.run(
            [PY, "-B", str(HELPER), "check-precondition",
             str(path), CHECKOUT],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            universal_newlines=True, timeout=10)
        return proc.returncode, proc.stdout or ""


class PluginPreconditionCliTests(unittest.TestCase):
    def test_good_inline_passes(self):
        rc, out = _cli([_init(GOOD_PLUGINS), GOOD_RESULT])
        self.assertEqual(rc, 0, out)
        self.assertNotIn("PRECONDITION FAILED", out)

    def test_installed_copy_fails(self):
        plugins = [{"name": "wand-whatsapp-agent",
                    "path": "/tmp/fake-installed/wand-whatsapp-agent",
                    "source": "wand-whatsapp-agent@alo-labs",
                    "version": "0.4.0"}]
        rc, out = _cli([_init(plugins), GOOD_RESULT])
        self.assertEqual(rc, 1, out)
        self.assertIn("PRECONDITION FAILED:", out)

    def test_non_inline_source_at_checkout_fails(self):
        plugins = [{"name": "wand-whatsapp-agent", "path": CHECKOUT,
                    "source": "wand-whatsapp-agent@alo-labs",
                    "version": "0.4.0"}]
        rc, out = _cli([_init(plugins), GOOD_RESULT])
        self.assertEqual(rc, 1, out)
        self.assertIn("PRECONDITION FAILED:", out)
        self.assertIn("@inline", out)

    def test_inline_source_at_wrong_path_fails(self):
        plugins = [{"name": "wand-whatsapp-agent",
                    "path": "/tmp/fake-elsewhere/wand",
                    "source": "wand-whatsapp-agent@inline",
                    "version": "0.4.0"}]
        rc, out = _cli([_init(plugins), GOOD_RESULT])
        self.assertEqual(rc, 1, out)
        self.assertIn("PRECONDITION FAILED:", out)

    def test_two_copies_fail(self):
        plugins = list(GOOD_PLUGINS) + [
            {"name": "wand-whatsapp-agent",
             "path": "/tmp/fake-installed/wand-whatsapp-agent",
             "source": "wand-whatsapp-agent@alo-labs",
             "version": "0.4.0"}]
        rc, out = _cli([_init(plugins), GOOD_RESULT])
        self.assertEqual(rc, 1, out)
        self.assertIn("PRECONDITION FAILED:", out)
        self.assertIn("exactly one", out)

    def test_zero_wand_plugins_fail(self):
        plugins = [{"name": "cc-plugin-verbs", "path": "builtin",
                    "source": "cc-plugin-verbs@builtin"}]
        rc, out = _cli([_init(plugins), GOOD_RESULT])
        self.assertEqual(rc, 1, out)
        self.assertIn("PRECONDITION FAILED:", out)

    def test_missing_init_fails(self):
        rc, out = _cli([GOOD_RESULT])
        self.assertEqual(rc, 1, out)
        self.assertIn("PRECONDITION FAILED:", out)

    def test_auth_not_logged_in_result_fails(self):
        events = [_init(GOOD_PLUGINS),
                  {"type": "result", "subtype": "success",
                   "result": "Not logged in \u00b7 Please run /login",
                   "is_error": True}]
        rc, out = _cli(events)
        self.assertEqual(rc, 1, out)
        self.assertIn("PRECONDITION FAILED:", out)
        self.assertIn("auth", out.lower())

    def test_auth_api_error_no_credential_fails(self):
        events = [_init(GOOD_PLUGINS),
                  {"type": "assistant", "error": "authentication_failed",
                   "api_error": "no_credential"},
                  {"type": "result", "subtype": "success",
                   "result": "done", "is_error": True,
                   "api_error": "no_credential",
                   "terminal_reason": "api_error"}]
        rc, out = _cli(events)
        self.assertEqual(rc, 1, out)
        self.assertIn("PRECONDITION FAILED:", out)
        self.assertIn("no_credential", out)


class BoundedHelperInvocationTests(unittest.TestCase):
    """exP regression: _cli must bound the helper subprocess wait.

    The 2026-12-18 macOS CI cancellations never reached a runner
    (runner_id 0, no steps -- hosted-runner acquisition failure),
    but _cli's unbounded subprocess.run would hang the whole suite
    forever if the helper ever stalled. A sleeper standing in for
    the helper must be cut off by timeout, well before it exits.
    """

    def test_cli_helper_hang_is_bounded_by_timeout(self):
        import time as _time
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            sleeper = Path(td) / "sleeper_helper.py"
            sleeper.write_text(
                "import time\ntime.sleep(15)\n", encoding="utf-8")
            saved = globals()["HELPER"]
            globals()["HELPER"] = str(sleeper)
            try:
                start = _time.monotonic()
                with self.assertRaises(subprocess.TimeoutExpired):
                    _cli([_init(GOOD_PLUGINS), GOOD_RESULT])
                elapsed = _time.monotonic() - start
            finally:
                globals()["HELPER"] = saved
        self.assertLess(elapsed, 15,
                        "helper wait was not bounded below its "
                        "natural completion (%.1fs)" % elapsed)


class PluginScenariosScriptTests(unittest.TestCase):
    def _block(self):
        script = _read("tests/e2e2/run_e2e2.sh")
        marker = 'if [ "${1:-}" = "plugin-scenarios" ]; then'
        self.assertIn(marker, script)
        return script.split(marker, 1)[1].split(
            'if [ "${1:-}" = "scenarios" ]', 1)[0]

    def test_no_isolated_config_dir_and_setting_sources_everywhere(self):
        block = self._block()
        self.assertNotIn("CLAUDE_CONFIG_DIR", block)
        self.assertIn("--setting-sources project,local", block)
        # Both claude invocations in run_plugin_turn (first + resume).
        self.assertEqual(block.count('"$CLAUDE" -p'), 2, block)
        self.assertGreaterEqual(
            block.count("--setting-sources project,local"), 2)

    def test_precondition_wired_and_loud(self):
        script = _read("tests/e2e2/run_e2e2.sh")
        block = self._block()
        self.assertIn("check-precondition", block)
        self.assertIn("PRECONDITION FAILED:", script)
        helper = _read("tests/e2e2/e2e2_helper.py")
        for needle in ("check-precondition",
                       "_plugin_precondition_reason",
                       "PRECONDITION FAILED:",
                       "precondition-good-inline",
                       "precondition-installed-copy-fails",
                       "precondition-two-copies-fails",
                       "precondition-auth-error-fails"):
            self.assertIn(needle, helper, "e2e2_helper.py missing: " + needle)

    def test_docs_describe_setting_sources_and_precondition(self):
        import re as _re
        for rel in ("docs/RUNBOOK.md", "help/PLUGINS.md"):
            text = _re.sub(r"\s+", " ", _read(rel))
            self.assertIn("--setting-sources project,local", text, rel)
            self.assertIn("PRECONDITION FAILED", text, rel)
            self.assertIn("@inline", text, rel)


if __name__ == "__main__":
    unittest.main()
