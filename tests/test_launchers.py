import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class LauncherTests(unittest.TestCase):
    def test_windows_launcher_uses_shared_browser_opener(self):
        launcher = (ROOT / "start_make_me_rich.bat").read_text(encoding="utf-8")

        self.assertIn("scripts\\open_dashboard.py", launcher)
        self.assertIn("scripts\\kis_check.py run", launcher)

    def test_linux_launcher_matches_main_windows_workflow(self):
        launcher = (ROOT / "start_make_me_rich.sh").read_text(encoding="utf-8")

        self.assertTrue(launcher.startswith("#!/usr/bin/env sh\nset -eu\n"))
        self.assertIn("sys.version_info < (3, 11)", launcher)
        self.assertIn('scripts/open_dashboard.py "$MMR_HOST" "$MMR_PORT"', launcher)
        self.assertIn(
            'scripts/kis_check.py run --host "$MMR_HOST" --port "$MMR_PORT"',
            launcher,
        )
        self.assertIn('export PYTHONPATH="$ROOT_DIR/src', launcher)
        self.assertNotIn("\r\n", launcher)

    def test_shared_browser_opener_exists_outside_platform_directories(self):
        self.assertTrue((ROOT / "scripts" / "open_dashboard.py").is_file())
        self.assertFalse((ROOT / "scripts" / "windows" / "open_dashboard.py").exists())


if __name__ == "__main__":
    unittest.main()
