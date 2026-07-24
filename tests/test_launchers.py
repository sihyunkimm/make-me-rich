import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import launch_app


ROOT = Path(__file__).resolve().parents[1]


class LauncherTests(unittest.TestCase):
    def test_windows_launcher_starts_app_without_browser_logic(self):
        launcher = (ROOT / "start_make_me_rich.bat").read_text(encoding="utf-8")

        self.assertIn("scripts\\launch_app.py run", launcher)
        self.assertNotIn("open_dashboard", launcher)
        self.assertNotIn("browser", launcher.lower())
        self.assertNotIn("http://", launcher)

    def test_linux_launcher_starts_app_without_browser_logic(self):
        launcher = (ROOT / "start_make_me_rich.sh").read_text(encoding="utf-8")

        self.assertTrue(launcher.startswith("#!/usr/bin/env sh\nset -eu\n"))
        self.assertIn("sys.version_info < (3, 11)", launcher)
        self.assertIn(
            'scripts/launch_app.py run --host "$MMR_HOST" --port "$MMR_PORT"',
            launcher,
        )
        self.assertNotIn("browser", launcher.lower())
        self.assertNotIn("http://", launcher)
        self.assertIn('export PYTHONPATH="$ROOT_DIR/src', launcher)
        self.assertNotIn("\r\n", launcher)

    def test_browser_opener_is_removed_and_cli_owns_link_output(self):
        self.assertTrue((ROOT / "scripts" / "launch_app.py").is_file())
        self.assertFalse((ROOT / "scripts" / "open_dashboard.py").exists())
        launch_source = (ROOT / "scripts" / "launch_app.py").read_text(
            encoding="utf-8"
        )
        cli_source = (ROOT / "src" / "make_me_rich" / "cli.py").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("open_dashboard", launch_source)
        self.assertNotIn("MMR_OPEN_BROWSER", launch_source)
        self.assertIn(
            'print(f"관리 페이지와 백엔드 시작: http://{args.host}:{args.port}")',
            cli_source,
        )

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
