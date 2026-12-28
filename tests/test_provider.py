from pathlib import Path
import os
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from harness.provider import CodexProvider
from harness.protocol import read_json, write_json


class ProviderTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.process = MagicMock(pid=123, returncode=0)
        self.project = {"root": str(self.directory)}
        self.task = {"authorization": {"mode": "modify"}, "timeout_seconds": 30}

    def invoke(self, role="worker"):
        with patch("harness.provider.shutil.which", return_value="codex.exe"), \
                patch("harness.provider.subprocess.Popen", return_value=self.process) as launch:
            value = CodexProvider()(role, "task with spaces and 中文", self.directory, self.project, self.task)
            return value, launch.call_args

    def test_role_sandbox_and_argument_boundaries(self):
        for role, mode, sandbox in (("worker", "modify", "workspace-write"),
                                    ("worker", "inspect", "read-only"),
                                    ("reviewer", "modify", "read-only"),
                                    ("adjuster", "modify", "workspace-write")):
            with self.subTest(role=role, mode=mode):
                write_json(self.directory / "report.json", {"example": True})
                self.task["authorization"]["mode"] = mode
                value, call = self.invoke(role)
                args = call.args[0]
                self.assertEqual(args[args.index("--sandbox") + 1], sandbox)
                self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", args)
                self.assertNotIn("-m", args)
                self.assertNotIn("shell", call.kwargs)
                self.assertEqual(value, {"example": True})
                self.process.communicate.assert_called_with("task with spaces and 中文", timeout=30)

    def test_nonzero_exit_is_not_success_even_if_report_exists(self):
        write_json(self.directory / "report.json", {"status": "ready"})
        self.process.returncode = 1
        with self.assertRaisesRegex(RuntimeError, "exited with code 1"):
            self.invoke()

    def test_missing_report_is_failure(self):
        with self.assertRaisesRegex(RuntimeError, "without a report"):
            self.invoke()

    @unittest.skipUnless(os.name == "nt", "Windows-specific backend selection")
    def test_windows_child_uses_mxc_without_changing_role_permissions(self):
        write_json(self.directory / "report.json", {"example": True})
        _, call = self.invoke("reviewer")
        args = call.args[0]
        self.assertIn('windows.sandbox="mxc"', args)
        self.assertEqual(args[args.index("--sandbox") + 1], "read-only")
        self.assertNotIn("--ignore-user-config", args)
        self.assertNotIn("--ignore-rules", args)

    def test_timeout_terminates_tree_and_records_interruption(self):
        self.process.communicate.side_effect = subprocess.TimeoutExpired("codex", 30)
        with patch("harness.provider.stop_process_tree") as stop:
            with self.assertRaises(subprocess.TimeoutExpired):
                self.invoke()
            stop.assert_called_once_with(self.process)
        self.assertEqual(read_json(self.directory / "process.json")["status"], "interrupted")


if __name__ == "__main__":
    unittest.main()
