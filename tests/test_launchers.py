import shutil
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from make_me_rich import cli
from scripts import launch_app


ROOT = Path(__file__).resolve().parents[1]


class LauncherTests(unittest.TestCase):
    def test_windows_launcher_starts_app_without_browser_logic(self):
        launcher = (ROOT / "start_make_me_rich.bat").read_text(encoding="utf-8")

        self.assertIn("scripts\\launch_app.py run", launcher)
        self.assertNotIn("open_dashboard", launcher)
        self.assertNotIn("browser", launcher.lower())
        self.assertNotIn("http://", launcher)

    def test_cli_owns_the_link_and_the_launch_scripts_stay_out_of_it(self):
        self.assertTrue((ROOT / "scripts" / "launch_app.py").is_file())
        launch_source = (ROOT / "scripts" / "launch_app.py").read_text(
            encoding="utf-8"
        )
        cli_source = (ROOT / "src" / "make_me_rich" / "cli.py").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("browser", launch_source.lower())
        self.assertIn('print(f"관리 페이지와 백엔드 시작: {url}")', cli_source)

    def test_dashboard_opens_in_its_own_window_not_a_tab(self):
        # webbrowser.open_new asks for a window and every mainstream browser
        # answers with a tab, so the browser has to be started by hand.
        with patch.object(cli, "_browser_executable", side_effect=lambda name: (
            f"/usr/bin/{name}" if name == "chrome" else None
        )):
            command = cli._new_window_command("http://127.0.0.1:8765")

        self.assertEqual(
            ["/usr/bin/chrome", "--new-window", "http://127.0.0.1:8765"], command
        )

    def test_firefox_gets_its_own_spelling_of_the_flag(self):
        with patch.object(cli, "_browser_executable", side_effect=lambda name: (
            f"/usr/bin/{name}" if name == "firefox" else None
        )):
            command = cli._new_window_command("http://127.0.0.1:8765")

        self.assertEqual(
            ["/usr/bin/firefox", "-new-window", "http://127.0.0.1:8765"], command
        )

    def test_windows_browsers_are_found_off_path(self):
        # Installers register browsers under App Paths, not on PATH, so a bare
        # PATH lookup finds nothing on Windows.
        if not sys.platform.startswith("win"):
            self.skipTest("Windows 레지스트리 조회는 Windows에서만 검증합니다.")
        self.assertIsNone(shutil.which("chrome.exe"))
        located = cli._browser_executable("chrome.exe")
        if located is None:
            self.skipTest("이 컴퓨터에 Chrome이 설치되어 있지 않습니다.")
        self.assertTrue(Path(located).is_file())

    def test_a_machine_with_no_known_browser_falls_back_to_the_default_one(self):
        with (
            patch.object(cli, "_new_window_command", return_value=None),
            patch.object(cli.webbrowser, "open_new", return_value=True) as fallback,
        ):
            self.assertTrue(cli.open_dashboard_window("http://127.0.0.1:8765"))

        fallback.assert_called_once_with("http://127.0.0.1:8765")

    def test_a_browser_that_will_not_start_is_reported_rather_than_assumed(self):
        with (
            patch.object(cli, "_new_window_command", return_value=["chrome"]),
            patch.object(cli.subprocess, "Popen", side_effect=OSError("no exec")),
            patch.object(cli.webbrowser, "open_new", return_value=False),
        ):
            self.assertFalse(cli.open_dashboard_window("http://127.0.0.1:8765"))

    def test_opening_the_window_can_be_switched_off(self):
        self.assertTrue(cli.build_parser().parse_args(["run", "--no-browser"]).no_browser)
        self.assertFalse(cli.build_parser().parse_args(["run"]).no_browser)

    def test_launch_app_calls_cli_without_starting_a_browser_thread(self):
        parsed = Mock(command="run")
        parser = Mock()
        parser.parse_args.return_value = parsed
        with (
            patch.object(launch_app, "build_parser", return_value=parser),
            patch.object(launch_app, "cli_main", return_value=7) as app,
        ):
            result = launch_app.main(["run", "--port", "8765"])

        self.assertEqual(7, result)
        app.assert_called_once_with(["run", "--port", "8765"])


if __name__ == "__main__":
    unittest.main()
