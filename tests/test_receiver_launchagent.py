"""Portable rendering contracts; these tests never install a launchd job."""
import plistlib
import io
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from launchagent import render_launchagent


class ReceiverLaunchAgentTests(unittest.TestCase):
    def setUp(self):
        self.options = dict(label="org.example.receiver", python="/example/bin/python3",
                            runtime="/example/private/runtime/receiver_supervisor.py",
                            config="/example/private/runtime/agent-config.json",
                            working_directory="/example/private", store="/example/private")
        self.config = render_launchagent(**self.options)

    def test_login_start_and_bounded_crash_recovery_preserve_clean_stop(self):
        self.assertEqual(self.config.get("KeepAlive"), {"SuccessfulExit": False})
        self.assertIs(self.config.get("RunAtLoad"), True)
        self.assertEqual(self.config.get("ThrottleInterval"), 60)

    def test_program_uses_only_supplied_absolute_runtime_and_config(self):
        self.assertEqual(self.config.get("Label"), self.options["label"])
        self.assertEqual(self.config.get("ProgramArguments"), [self.options["python"],
                         self.options["runtime"], "--config", self.options["config"]])
        self.assertEqual(self.config.get("WorkingDirectory"), self.options["working_directory"])

    def test_private_log_paths_and_umask(self):
        self.assertEqual(self.config.get("Umask"), 0o077)
        for key in ("StandardOutPath", "StandardErrorPath"):
            self.assertEqual(Path(self.config.get(key, "/")).parent, Path(self.options["store"]))
        self.assertNotEqual(self.config.get("StandardOutPath"), self.config.get("StandardErrorPath"))

    def test_orphan_cleanup_shutdown_budget_and_standard_io_class(self):
        self.assertIs(self.config.get("AbandonProcessGroup"), False)
        self.assertEqual(self.config.get("ExitTimeOut"), 35)
        self.assertEqual(self.config.get("ProcessType"), "Standard")

    def test_rendered_dictionary_round_trips_as_a_plist(self):
        self.assertEqual(plistlib.loads(plistlib.dumps(self.config)), self.config)

    def test_relative_empty_and_invalid_input_is_rejected(self):
        for key, value in (("python", "python3"), ("runtime", "runtime.py"),
                           ("config", "agent-config.json"), ("config", ""),
                           ("config", "/"), ("python", "/"), ("runtime", "/"),
                           ("working_directory", "."), ("store", "relative"),
                           ("label", "invalid label"), ("label", "")):
            with self.subTest(key=key, value=value):
                options = dict(self.options)
                options[key] = value
                with self.assertRaises(ValueError):
                    render_launchagent(**options)

    def test_cli_emits_only_reviewable_xml_with_explicit_config(self):
        import launchagent
        args = ["--config", self.options["config"], "--python", self.options["python"],
                "--runtime", self.options["runtime"], "--label", self.options["label"]]
        with patch.object(launchagent, "load_config", return_value=SimpleNamespace(store=Path(self.options["store"]))) as load, \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(launchagent.main(args), 0)
        load.assert_called_once_with(self.options["config"])
        self.assertEqual(plistlib.loads(output.getvalue().encode()), self.config)

    def test_cli_rejects_relative_config_before_loading_or_rendering(self):
        import launchagent
        args = ["--config", "relative.json", "--python", self.options["python"],
                "--runtime", self.options["runtime"], "--label", self.options["label"]]
        with patch.object(launchagent, "load_config") as load, \
             patch("sys.stdout", new_callable=io.StringIO) as output, \
             patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(launchagent.main(args), 2)
        self.assertEqual(load.call_count, 0)
        self.assertEqual(output.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
