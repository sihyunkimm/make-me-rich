import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from make_me_rich.cli import _ensure_snapshot_fresh, main
from make_me_rich.openai_client import OpenAIApiError
from make_me_rich.config import KisSettings, OpenAISettings
from make_me_rich.storage import SnapshotStore


class CliTests(unittest.TestCase):
    def test_stale_snapshot_is_rejected_before_analysis(self):
        now = datetime(2026, 7, 1, 3, 0, tzinfo=timezone.utc)
        snapshot = {"captured_at": (now - timedelta(minutes=31)).isoformat()}

        with self.assertRaisesRegex(OpenAIApiError, "30분보다 오래"):
            _ensure_snapshot_fresh(snapshot, 30, now)

    def test_recent_snapshot_is_allowed(self):
        now = datetime(2026, 7, 1, 3, 0, tzinfo=timezone.utc)
        snapshot = {"captured_at": (now - timedelta(minutes=5)).isoformat()}

        _ensure_snapshot_fresh(snapshot, 30, now)

    def test_shadow_run_saves_snapshot_and_analysis(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "shadow.db"
            analysis = {
                "response_id": "resp_test",
                "model": "gpt-5.4-mini",
                "result": {
                    "decision": "hold",
                    "summary": "추가 시장 데이터가 필요합니다.",
                    "confidence": 0.8,
                    "observations": [],
                    "risks": [],
                    "data_gaps": ["시장 데이터"],
                },
            }

            with (
                patch(
                    "make_me_rich.cli.KisSettings.from_env",
                    return_value=KisSettings("paper", "key", "secret", "12345678"),
                ),
                patch("make_me_rich.cli.KisClient"),
                patch(
                    "make_me_rich.cli._collect_snapshot",
                    return_value={"positions": [], "summary": []},
                ),
                patch(
                    "make_me_rich.cli.OpenAISettings.from_env",
                    return_value=OpenAISettings("test-key"),
                ),
                patch("make_me_rich.cli.OpenAIClient") as openai_client,
            ):
                openai_client.return_value.analyze_snapshot = Mock(return_value=analysis)
                exit_code = main(["shadow-run", "--db", str(database)])

            store = SnapshotStore(database)
            self.assertEqual(0, exit_code)
            self.assertEqual(1, store.latest()["id"])
            self.assertEqual(1, store.latest_analysis()["snapshot_id"])
            self.assertEqual("hold", store.latest_analysis()["result"]["decision"])


if __name__ == "__main__":
    unittest.main()
