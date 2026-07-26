import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from make_me_rich.universe import UniverseError, add_universe_candidates, load_universe


class UniverseTests(unittest.TestCase):
    def test_loads_supported_instruments_and_adds_candidates(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "universe.toml"
            path.write_text(
                """
version = 1
[[instruments]]
symbol = "AAPL"
name = "Apple"
market = "NASD"
currency = "USD"
""".strip(),
                encoding="utf-8",
            )

            instruments = load_universe(path)
            positions = []
            add_universe_candidates(positions, instruments)

        candidate = next(item for item in positions if item["pdno"] == "AAPL")
        self.assertEqual("0", candidate["hldg_qty"])
        self.assertTrue(candidate["eligible_for_proposal"])

    def test_existing_position_is_marked_without_duplication(self):
        positions = [{"pdno": "005930", "hldg_qty": "2"}]
        instruments = [
            {"symbol": "005930", "name": "삼성전자", "market": "KRX", "currency": "KRW"}
        ]

        add_universe_candidates(positions, instruments)

        self.assertEqual(1, len(positions))
        self.assertTrue(positions[0]["eligible_for_proposal"])

    def test_project_default_universe_has_domestic_and_us_basics(self):
        instruments = load_universe(Path("config/universe.toml"))
        symbols = {item["symbol"] for item in instruments}

        self.assertTrue(
            {"005930", "000660", "AAPL", "MSFT", "NVDA", "SPY", "BIL", "SGOV"}.issubset(
                symbols
            )
        )

    def test_missing_default_config_uses_basic_universe(self):
        with patch.object(Path, "exists", return_value=False):
            instruments = load_universe(Path("config/universe.toml"))

        self.assertEqual(62, len(instruments))
        self.assertTrue(
            {"SPY", "BIL", "SGOV"}.issubset(item["symbol"] for item in instruments)
        )

    def test_market_currency_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "universe.toml"
            path.write_text(
                """
version = 1
[[instruments]]
symbol = "AAPL"
name = "Apple"
market = "NASD"
currency = "KRW"
""".strip(),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(UniverseError, "통화"):
                load_universe(path)


if __name__ == "__main__":
    unittest.main()
