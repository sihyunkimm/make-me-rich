import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from make_me_rich.scheduler import ScheduleError, ScheduleSettings, ShadowScheduler


class ScheduleSettingsTests(unittest.TestCase):
    def test_loads_schedule_and_finds_next_weekday_run(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "schedule.toml"
            path.write_text(
                """
[schedule]
timezone = "Asia/Seoul"
times = ["09:10"]
weekdays = [1, 2, 3, 4, 5]
poll_interval_seconds = 30
""".strip(),
                encoding="utf-8",
            )
            settings = ScheduleSettings.from_toml(path)

        friday_after_run = datetime(2026, 7, 3, 1, 0, tzinfo=timezone.utc)
        next_run = settings.next_run(friday_after_run)

        self.assertEqual("2026-07-06T09:10:00+09:00", next_run.isoformat())

    def test_rejects_invalid_schedule_time(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "schedule.toml"
            path.write_text(
                '[schedule]\ntimezone = "Asia/Seoul"\ntimes = ["25:00"]',
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ScheduleError, "HH:MM"):
                ScheduleSettings.from_toml(path)


class ShadowSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.settings = ScheduleSettings(
            timezone_name="Asia/Seoul",
            times=("09:10",),
            weekdays=(1, 2, 3, 4, 5),
            poll_interval_seconds=30,
        )

    def test_runs_only_once_during_scheduled_minute(self):
        scheduler = ShadowScheduler(self.settings)
        calls = []
        scheduled_time = datetime(2026, 7, 1, 0, 10, 5, tzinfo=timezone.utc)

        first = scheduler.run_pending(scheduled_time, lambda: calls.append("run"))
        second = scheduler.run_pending(scheduled_time, lambda: calls.append("run"))

        self.assertTrue(first)
        self.assertFalse(second)
        self.assertEqual(["run"], calls)

    def test_does_not_run_outside_scheduled_minute(self):
        scheduler = ShadowScheduler(self.settings)
        calls = []

        ran = scheduler.run_pending(
            datetime(2026, 7, 1, 0, 11, tzinfo=timezone.utc),
            lambda: calls.append("run"),
        )

        self.assertFalse(ran)
        self.assertEqual([], calls)


if __name__ == "__main__":
    unittest.main()
