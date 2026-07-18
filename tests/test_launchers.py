import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import launch_app, open_dashboard


ROOT = Path(__file__).resolve().parents[1]


class LauncherTests(unittest.TestCase):
    def test_windows_launcher_uses_non_blocking_app_launcher(self):
        launcher = (ROOT / "start_make_me_rich.bat").read_text(encoding="utf-8")

        self.assertIn("scripts\\launch_app.py run", launcher)
        self.assertNotIn("scripts\\open_dashboard.py", launcher)
        self.assertNotIn("start \"Make Me Rich browser opener\"", launcher)

    def test_linux_launcher_matches_main_windows_workflow(self):
        launcher = (ROOT / "start_make_me_rich.sh").read_text(encoding="utf-8")

        self.assertTrue(launcher.startswith("#!/usr/bin/env sh\nset -eu\n"))
        self.assertIn("sys.version_info < (3, 11)", launcher)
        self.assertIn(
            'scripts/launch_app.py run --host "$MMR_HOST" --port "$MMR_PORT"',
            launcher,
        )
        self.assertNotIn("OPENER_PID", launcher)
        self.assertIn('export PYTHONPATH="$ROOT_DIR/src', launcher)
        self.assertNotIn("\r\n", launcher)

    def test_shared_browser_opener_exists_outside_platform_directories(self):
        self.assertTrue((ROOT / "scripts" / "open_dashboard.py").is_file())
        self.assertTrue((ROOT / "scripts" / "launch_app.py").is_file())
        self.assertFalse((ROOT / "scripts" / "windows" / "open_dashboard.py").exists())

    def test_browser_opener_starts_in_parallel_without_blocking_app(self):
        parsed = Mock(command="run", host="127.0.0.1", port=8765)
        parser = Mock()
        parser.parse_args.return_value = parsed
        events = []
        thread_options = {}

        class FakeThread:
            def __init__(self, **kwargs):
                thread_options.update(kwargs)

            def start(self):
                events.append("browser")

        with (
            patch.object(launch_app, "build_parser", return_value=parser),
            patch.object(launch_app, "Thread", FakeThread),
            patch.object(
                launch_app,
                "cli_main",
                side_effect=lambda argv: events.append("app") or 7,
            ),
            patch.dict("os.environ", {"MMR_OPEN_BROWSER": "1"}),
        ):
            result = launch_app.main(["run", "--port", "8765"])

        self.assertEqual(7, result)
        self.assertEqual(["browser", "app"], events)
        self.assertTrue(thread_options["daemon"])
        self.assertEqual("make-me-rich-browser-opener", thread_options["name"])

    def test_browser_opener_can_be_removed_without_changing_app_launch(self):
        parsed = Mock(command="run", host="127.0.0.1", port=8765)
        parser = Mock()
        parser.parse_args.return_value = parsed
        with (
            patch.object(launch_app, "build_parser", return_value=parser),
            patch.object(launch_app, "Thread") as thread,
            patch.object(launch_app, "cli_main", return_value=0) as app,
            patch.dict("os.environ", {"MMR_OPEN_BROWSER": "0"}),
        ):
            result = launch_app.main(["run"])

        self.assertEqual(0, result)
        thread.assert_not_called()
        app.assert_called_once_with(["run"])

    def test_browser_is_not_opened_when_dashboard_never_becomes_ready(self):
        with (
            patch.object(open_dashboard, "wait_until_ready", return_value=False),
            patch.object(open_dashboard.webbrowser, "open") as browser,
        ):
            opened = open_dashboard.open_dashboard_when_ready("127.0.0.1", 8765)

        self.assertFalse(opened)
        browser.assert_not_called()

    def test_dashboard_readiness_timeout_is_reported_without_exception(self):
        with (
            patch.object(
                open_dashboard.socket,
                "create_connection",
                side_effect=OSError("not ready"),
            ),
            patch.object(open_dashboard.time, "sleep") as sleep,
        ):
            ready = open_dashboard.wait_until_ready("127.0.0.1", 8765, attempts=2)

        self.assertFalse(ready)
        self.assertEqual(2, sleep.call_count)

    def test_browser_failure_is_contained(self):
        with (
            patch.object(open_dashboard, "wait_until_ready", return_value=True),
            patch.object(
                open_dashboard.webbrowser,
                "open",
                side_effect=open_dashboard.webbrowser.Error("browser unavailable"),
            ),
        ):
            opened = open_dashboard.open_dashboard_when_ready("127.0.0.1", 8765)

        self.assertFalse(opened)


if __name__ == "__main__":
    unittest.main()
