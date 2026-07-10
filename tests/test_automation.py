import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from make_me_rich.automation import AutomationPolicyError, AutomationSettings, write_automation_settings


class AutomationSettingsTests(unittest.TestCase):
    def test_interval_is_due_after_configured_hours(self):
        settings = AutomationSettings(
            enabled=True,
            interval_value=2,
            interval_unit="hours",
            configured_at=datetime(2026, 7, 10, 0, 0, tzinfo=timezone.utc),
        )

        self.assertFalse(settings.is_due(None, datetime(2026, 7, 10, 1, 59, tzinfo=timezone.utc)))
        self.assertTrue(settings.is_due(None, datetime(2026, 7, 10, 2, 0, tzinfo=timezone.utc)))

    def test_openai_policy_cannot_enable_automatic_orders(self):
        with self.assertRaisesRegex(AutomationPolicyError, "OpenAI"):
            AutomationSettings(
                enabled=True,
                interval_value=1,
                interval_unit="days",
                model_provider="openai",
            ).validate()

    def test_settings_are_persisted_for_backend_process(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "schedule.toml"
            saved = write_automation_settings(
                path,
                AutomationSettings(enabled=True, interval_value=3, interval_unit="days"),
            )
            loaded = AutomationSettings.from_toml(path)

        self.assertEqual(saved.interval_value, loaded.interval_value)
        self.assertEqual("days", loaded.interval_unit)
        self.assertTrue(loaded.enabled)


if __name__ == "__main__":
    unittest.main()
