import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from make_me_rich.ollama_client import OllamaClient, _is_fund
from make_me_rich.risk import instrument_country
from make_me_rich.universe import (
    DEFAULT_INSTRUMENTS,
    UniverseError,
    add_universe_candidates,
    load_universe,
)


class UniverseTests(unittest.TestCase):
    def test_loads_supported_instruments_and_adds_candidates(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "universe.toml"
            path.write_text(
                """
version = 1
[[instruments]]
symbol = "360750"
name = "TIGER 미국S&P500"
market = "KRX"
currency = "KRW"
""".strip(),
                encoding="utf-8",
            )

            instruments = load_universe(path)
            positions = []
            add_universe_candidates(positions, instruments)

        candidate = next(item for item in positions if item["pdno"] == "360750")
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

    def test_an_overseas_instrument_is_refused_when_the_config_is_read(self):
        """A paper overseas order is funded by the broker's own per-currency
        buying power, not by the 원화 예수금, so it is a purchase the account
        has no way to pay for. Such a row used to be accepted and then dropped
        without a word, which is how a config went on naming five US stocks
        that no plan could ever act on."""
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

            with self.assertRaisesRegex(UniverseError, "KRX"):
                load_universe(path)

    def test_project_config_only_ever_offers_krx_candidates(self):
        # An older config may still list overseas symbols. What matters is what
        # gets offered to the model, not what the file happens to contain.
        positions = []

        add_universe_candidates(
            positions, load_universe(Path("config/universe.toml"))
        )

        offered = {item["pdno"] for item in positions}
        self.assertTrue({"005930", "000660", "360750", "133690"}.issubset(offered))
        self.assertEqual(
            [], [item["pdno"] for item in positions if item["market"] != "KRX"]
        )

    def test_missing_default_config_uses_basic_universe(self):
        with patch.object(Path, "exists", return_value=False):
            instruments = load_universe(Path("config/universe.toml"))

        symbols = [item["symbol"] for item in instruments]
        self.assertEqual(len(symbols), len(set(symbols)))
        self.assertTrue(
            {"005930", "360750", "133690", "153130"}.issubset(set(symbols))
        )
        # Both halves have to survive: the funds are the only way this account
        # reaches an asset class other than a Korean company.
        funds = [item for item in instruments if _is_fund(item["name"])]
        self.assertGreaterEqual(len(funds), 20)
        self.assertGreaterEqual(len(instruments) - len(funds), 20)

    def test_every_built_in_name_classifies_as_what_it_is(self):
        """The names are what the classifiers read: a fund is told from a
        company by its sponsor brand, and a fund's country by the market its
        name points at. A company named 미국물산 or 히어로즈산업 would be
        sorted as an American fund on its name alone."""
        instruments = DEFAULT_INSTRUMENTS
        companies = [item for item in instruments if not _is_fund(item["name"])]
        funds = [item for item in instruments if _is_fund(item["name"])]

        self.assertEqual(30, len(companies))
        for item in companies:
            position = {"market": "KRX", "prdt_name": item["name"]}
            self.assertEqual(
                "individual_stocks",
                OllamaClient._allocation_bucket(item["symbol"], position),
                item["name"],
            )
            self.assertEqual("KR", instrument_country(position), item["name"])
        # And the funds still reach past Korea, which is why they are here.
        self.assertEqual(
            {"KR", "US", "EU", "CN", "JP"},
            {
                instrument_country({"market": "KRX", "prdt_name": item["name"]})
                for item in funds
            },
        )

    def test_market_currency_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "universe.toml"
            path.write_text(
                """
version = 1
[[instruments]]
symbol = "005930"
name = "삼성전자"
market = "KRX"
currency = "USD"
""".strip(),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(UniverseError, "통화"):
                load_universe(path)


if __name__ == "__main__":
    unittest.main()
