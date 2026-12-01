"""O monitor_io: log no stderr, escrita atômica em disco, lock e notificador do sistema."""

import base64
import json
import subprocess
import sys
import tempfile
import unittest
from io import StringIO
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import monitor_io


class NotificationTests(unittest.TestCase):
    def test_windows_keeps_untrusted_text_out_of_code(self):
        title = 'GitLab: "aspas" e acentos'
        message = 'Título $(Write-Output INDEVIDO); & | ` <b> → 👍\nOutra linha'
        with patch.object(monitor_io.sys, "platform", "win32"), \
             patch.object(monitor_io.shutil, "which", return_value="powershell.exe"), \
             patch.object(monitor_io.subprocess, "run") as run:
            self.assertTrue(monitor_io.notify(title, message))
        command = run.call_args.args[0]
        code = base64.b64decode(command[-1]).decode("utf-16-le")
        self.assertEqual(code, monitor_io.WINDOWS_NOTIFY_SCRIPT)
        self.assertNotIn(message, code)
        self.assertNotIn(title, command)
        self.assertEqual(json.loads(run.call_args.kwargs["input"]), {"title": title, "message": message})
        self.assertTrue(run.call_args.kwargs["input"].isascii())
        self.assertIn("-Sta", command)

    def test_windows_summarizes_long_payload_without_breaking_emoji(self):
        with patch.object(monitor_io.sys, "platform", "win32"), \
             patch.object(monitor_io.shutil, "which", return_value="powershell.exe"), \
             patch.object(monitor_io.subprocess, "run") as run:
            monitor_io.notify("👍" * 40, "👍" * 200)
        payload = json.loads(run.call_args.kwargs["input"])
        for key, limit in (("title", 63), ("message", 255)):
            self.assertLessEqual(len(payload[key].encode("utf-16-le")) // 2, limit)
            self.assertTrue(payload[key].endswith("…"))
            self.assertNotIn("\ufffd", payload[key])

    def test_linux_passes_literal_arguments_and_escapes_markup(self):
        with patch.object(monitor_io.sys, "platform", "linux"), \
             patch.object(monitor_io.shutil, "which", return_value="/usr/bin/notify-send"), \
             patch.object(monitor_io.subprocess, "run") as run:
            self.assertTrue(monitor_io.notify("--help", '<b>MR</b> & $(literal)\n👍'))
        self.assertEqual(run.call_args.args[0], ["/usr/bin/notify-send", "--app-name=GitLab Monitor",
                                                "--", "--help", "&lt;b&gt;MR&lt;/b&gt; &amp; $(literal)\n👍"])
        self.assertNotIn("shell", run.call_args.kwargs)

    def test_missing_dependency_is_actionable_and_does_not_launch_process(self):
        for platform, executable in (("win32", "powershell.exe"), ("linux", "notify-send")):
            with self.subTest(platform=platform), patch.object(monitor_io.sys, "platform", platform), \
                 patch.object(monitor_io.shutil, "which", return_value=None), \
                 patch.object(monitor_io.subprocess, "run") as run, patch.object(monitor_io, "log") as log:
                self.assertFalse(monitor_io.notify("GitLab", "Teste"))
                run.assert_not_called()
                self.assertIn(executable, log.call_args.args[0])
                if platform == "linux":
                    self.assertIn("libnotify-bin", log.call_args.args[0])

    def test_failures_report_different_causes_on_both_platforms(self):
        for platform in ("win32", "linux"):
            failures = [
                (subprocess.CalledProcessError(
                     1, "helper", stderr=b"ParserError / DBus ServiceUnknown"),
                 "exit code 1", "ServiceUnknown"),
                (subprocess.TimeoutExpired("helper", 45), "timeout", None),
                (OSError("Access denied"), "start notifier", "Access denied"),
            ]
            for error, expected, detail in failures:
                with self.subTest(platform=platform, error=type(error).__name__), \
                     patch.object(monitor_io.sys, "platform", platform), \
                     patch.object(monitor_io.shutil, "which", return_value="helper"), \
                     patch.object(monitor_io.subprocess, "run", side_effect=error), \
                     patch.object(monitor_io, "log") as log:
                    self.assertFalse(monitor_io.notify("GitLab", "Teste"))
                    self.assertIn(expected, log.call_args.args[0])
                    if detail:
                        self.assertIn(detail, log.call_args.args[0])


class LogTests(unittest.TestCase):
    def test_log_indents_continuation_lines(self):
        # O log mora no stderr: o stdout é só do relatório.
        with patch.object(monitor_io.sys, "stderr", StringIO()) as stream:
            monitor_io.log("!1 — MR 1\nLIKES 0 → 2\nhttps://gitlab.example/x")
            printed = stream.getvalue()
        self.assertNotIn("\nLIKES", printed)
        self.assertIn("\n  LIKES 0 → 2\n  https://gitlab.example/x", printed)

    def test_notification_passes_text_as_data(self):
        with patch.object(monitor_io.sys, "platform", "darwin"), \
             patch.object(monitor_io.shutil, "which", return_value="osascript"), \
             patch.object(monitor_io.subprocess, "run") as run:
            monitor_io.notify("GitLab", 'Título "com aspas" $(literal)')
            self.assertEqual(run.call_args.args[0][-1], 'Título "com aspas" $(literal)')


class SaveTests(unittest.TestCase):
    def test_save_is_atomic(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "state.json"
            monitor_io.save(state, {"mrs": {}})
            original = state.read_bytes()
            with patch.object(monitor_io.os, "fsync", side_effect=OSError):
                with self.assertRaises(OSError):
                    monitor_io.save(state, {"mrs": {"1": {}}})
            self.assertEqual(state.read_bytes(), original)


class LockTests(unittest.TestCase):
    def test_second_lock_on_the_same_file_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.lock"
            handle = monitor_io.acquire_lock(path)
            try:
                with self.assertRaises(ValueError):
                    monitor_io.acquire_lock(path)
            finally:
                handle.close()
            monitor_io.acquire_lock(path).close()


class FolderAndVersionTests(unittest.TestCase):
    def test_root_is_the_scripts_folder_and_version_is_text(self):
        self.assertTrue((monitor_io.ROOT / "gitlab_monitor.py").is_file())
        self.assertIsInstance(monitor_io.VERSION, str)
        self.assertTrue(monitor_io.VERSION)
