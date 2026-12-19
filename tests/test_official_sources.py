import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from make_me_rich.official_sources import (
    _ECOS_DEFAULT_LOOKBACK_DAYS,
    _ecos_period,
    EcosClient,
    OfficialDataError,
    collect_official_context,
)


class EcosClientTests(unittest.TestCase):
    def test_converts_latest_series_value_without_exposing_key(self):
        client = EcosClient("secret-ecos-key")
        client._get_json = Mock(
            return_value={
                "StatisticSearch": {
                    "row": [
                        {
                            "STAT_NAME": "원/미국달러 환율",
                            "TIME": "20260701",
                            "DATA_VALUE": "1380.5",
                            "UNIT_NAME": "원",
                        }
                    ]
                }
            }
        )

        item = client.fetch_latest(
            "731Y001",
            "D",
            "0000001",
            "20260701",
            "20260701",
            currency="USD",
            now=datetime(2026, 7, 1, 3, tzinfo=timezone.utc),
        )

        self.assertEqual("fx", item["category"])
        self.assertIn("1380.5", item["summary"])
        self.assertEqual("USD", item["data"]["currency"])
        self.assertEqual("1380.5", item["data"]["value"])
        self.assertEqual(1, item["data"]["quote_unit"])
        self.assertNotIn("secret-ecos-key", item["source"]["url"])

    def test_the_newest_reading_is_read_even_past_the_first_page(self):
        """ECOS pages from the oldest reading, so a wide `lookback_days` on a
        daily series pushes today's rate off page one. Reading the end of that
        page reported a months-old rate as current - and order sizes are
        computed from the rate."""
        client = EcosClient("secret-ecos-key")

        def page(url):
            parts = url.split("/")
            first, last = parts[parts.index("kr") + 1 : parts.index("kr") + 3]
            if (first, last) == ("1", "100"):
                return {
                    "StatisticSearch": {
                        "list_total_count": 142,
                        "row": [
                            {"TIME": "20260101", "DATA_VALUE": "1200.0",
                             "STAT_NAME": "원/미국달러 환율", "UNIT_NAME": "원"},
                            {"TIME": "20260520", "DATA_VALUE": "1250.0",
                             "STAT_NAME": "원/미국달러 환율", "UNIT_NAME": "원"},
                        ],
                    }
                }
            self.assertEqual(("43", "142"), (first, last))
            return {
                "StatisticSearch": {
                    "list_total_count": 142,
                    "row": [
                        {"TIME": "20260521", "DATA_VALUE": "1251.0",
                         "STAT_NAME": "원/미국달러 환율", "UNIT_NAME": "원"},
                        {"TIME": "20260827", "DATA_VALUE": "1393.0",
                         "STAT_NAME": "원/미국달러 환율", "UNIT_NAME": "원"},
                    ],
                }
            }

        client._get_json = Mock(side_effect=page)

        item = client.fetch_latest(
            "731Y001", "D", "0000001", "20260101", "20260827",
            currency="USD",
        )

        self.assertEqual("1393.0", item["data"]["value"])
        self.assertEqual("20260827", item["data"]["period"])
        self.assertEqual(2, client._get_json.call_count)

    def test_one_page_of_readings_is_not_fetched_twice(self):
        client = EcosClient("secret-ecos-key")
        client._get_json = Mock(
            return_value={
                "StatisticSearch": {
                    "list_total_count": 5,
                    "row": [
                        {"TIME": "20260826", "DATA_VALUE": "1390.0",
                         "STAT_NAME": "원/미국달러 환율", "UNIT_NAME": "원"},
                        {"TIME": "20260827", "DATA_VALUE": "1393.0",
                         "STAT_NAME": "원/미국달러 환율", "UNIT_NAME": "원"},
                    ],
                }
            }
        )

        item = client.fetch_latest(
            "731Y001", "D", "0000001", "20260820", "20260827", currency="USD"
        )

        self.assertEqual("1393.0", item["data"]["value"])
        client._get_json.assert_called_once()

class OfficialContextCollectorTests(unittest.TestCase):
    @patch("make_me_rich.official_sources.EcosClient.fetch_latest")
    def test_collects_only_configured_official_sources(self, fetch_latest):
        fetch_latest.return_value = {
            "category": "fx",
            "title": "원/달러 환율",
            "summary": "20260701 기준 1300 원",
            "symbols": [],
            "source": {
                "name": "한국은행 ECOS",
                "url": "https://ecos.bok.or.kr/",
                "published_at": "2026-07-01T00:00:00+00:00",
            },
        }
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "official.toml"
            path.write_text(
                """
version = 1
[ecos]
series = [
  { stat_code = "731Y001", cycle = "D", item_code = "0000001", category = "fx" }
]
""".strip(),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"ECOS_API_KEY": "test-key"}, clear=True):
                context = collect_official_context(
                    path,
                    Path("missing.env"),
                    now=datetime(2026, 7, 1, 3, tzinfo=timezone.utc),
                )

        self.assertEqual(1, len(context["items"]))
        self.assertEqual("fx", context["items"][0]["category"])

    def test_missing_provider_credential_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "official.toml"
            path.write_text(
                'version = 1\n[ecos]\nseries = [{ stat_code = "x", cycle = "D", item_code = "y" }]',
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True):
                with self.assertRaisesRegex(OfficialDataError, "ECOS_API_KEY"):
                    collect_official_context(path, Path("missing.env"))

    def test_company_filings_are_no_longer_collected(self):
        """Filings were dropped: per-company news does not scale and did not
        help a whole-portfolio allocation decision."""
        import make_me_rich.official_sources as official_sources

        self.assertFalse(hasattr(official_sources, "DartClient"))
        self.assertFalse(hasattr(official_sources, "SecClient"))
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "official.toml"
            path.write_text(
                'version = 1\n[sec]\ncompanies = [{ symbol = "AAPL", cik = "0000320193" }]',
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True):
                with self.assertRaisesRegex(OfficialDataError, "수집할"):
                    collect_official_context(path, Path("missing.env"))


class EcosPeriodTests(unittest.TestCase):
    """ECOS wants the window in the series' own cycle, not in dates."""

    MOMENT = datetime(2026, 8, 22, tzinfo=timezone.utc)

    def test_each_cycle_gets_the_shape_ecos_expects(self):
        self.assertEqual("20260822", _ecos_period(self.MOMENT, "D"))
        self.assertEqual("202608", _ecos_period(self.MOMENT, "M"))
        self.assertEqual("2026Q3", _ecos_period(self.MOMENT, "A".replace("A", "Q")))
        self.assertEqual("2026", _ecos_period(self.MOMENT, "A"))

    def test_quarter_boundaries(self):
        for month, quarter in ((1, 1), (3, 1), (4, 2), (6, 2), (7, 3), (9, 3), (10, 4), (12, 4)):
            moment = self.MOMENT.replace(month=month)
            self.assertEqual(f"2026Q{quarter}", _ecos_period(moment, "Q"))

    def test_cycle_is_case_and_space_tolerant(self):
        self.assertEqual("202608", _ecos_period(self.MOMENT, " m "))

    def test_an_unknown_cycle_is_rejected_rather_than_sent(self):
        with self.assertRaisesRegex(OfficialDataError, "지원하지 않는 ECOS 주기"):
            _ecos_period(self.MOMENT, "W")

    def test_a_monthly_series_looks_back_far_enough_to_find_a_row(self):
        # A 7-day window can miss a monthly release entirely; the default has to
        # cover the publication lag.
        self.assertGreaterEqual(_ECOS_DEFAULT_LOOKBACK_DAYS["M"], 60)
        self.assertEqual(7, _ECOS_DEFAULT_LOOKBACK_DAYS["D"])


class EcosSeriesFailureTests(unittest.TestCase):
    """One bad statistic code must not take the exchange rate down with it."""

    CONFIG = """
version = 1
[ecos]
series = [
  { stat_code = "731Y001", cycle = "D", item_code = "0000001", category = "fx", currency = "USD" },
  { stat_code = "BADCODE", cycle = "D", item_code = "9999999", category = "market" }
]
""".strip()

    FX_ITEM = {
        "category": "fx",
        "title": "원/달러 환율",
        "summary": "20260822 기준 1393 원",
        "symbols": [],
        "source": {
            "name": "한국은행 ECOS",
            "url": "https://ecos.bok.or.kr/",
            "published_at": "2026-08-22T00:00:00+00:00",
        },
    }

    def _collect(self, side_effect):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "official.toml"
            path.write_text(self.CONFIG, encoding="utf-8")
            with (
                patch.dict(os.environ, {"ECOS_API_KEY": "k"}, clear=True),
                patch(
                    "make_me_rich.official_sources.EcosClient.fetch_latest",
                    side_effect=side_effect,
                ),
            ):
                return collect_official_context(
                    path,
                    Path("missing.env"),
                    now=datetime(2026, 8, 22, tzinfo=timezone.utc),
                )

    def test_a_bad_macro_code_is_skipped_and_the_rate_survives(self):
        context = self._collect([self.FX_ITEM, OfficialDataError("no rows")])

        self.assertEqual(1, len(context["items"]))
        self.assertEqual("fx", context["items"][0]["category"])

    def test_a_broken_exchange_rate_still_stops_the_run(self):
        # Order quantities are computed from it; carrying on would be worse.
        with self.assertRaises(OfficialDataError):
            self._collect([OfficialDataError("no rows"), self.FX_ITEM])


class EcosTitleTests(unittest.TestCase):
    def _fetch(self, row):
        client = EcosClient("key")
        with patch.object(
            EcosClient, "_get_json", return_value={"StatisticSearch": {"row": [row]}}
        ):
            return client.fetch_latest(
                "817Y002", "D", row["ITEM_CODE1"], "20260815", "20260822",
                category="market",
                now=datetime(2026, 8, 22, tzinfo=timezone.utc),
            )

    def test_series_sharing_a_table_are_told_apart(self):
        # Both of these are 시장금리(일별); the table name alone made them
        # indistinguishable in the sources list and in the AI input.
        three = self._fetch({
            "STAT_NAME": "1.3.2.1. 시장금리(일별)", "ITEM_NAME1": "국고채(3년)",
            "ITEM_CODE1": "010200000", "DATA_VALUE": "2.88",
            "UNIT_NAME": "연%", "TIME": "20260822",
        })
        ten = self._fetch({
            "STAT_NAME": "1.3.2.1. 시장금리(일별)", "ITEM_NAME1": "국고채(10년)",
            "ITEM_CODE1": "010210000", "DATA_VALUE": "3.21",
            "UNIT_NAME": "연%", "TIME": "20260822",
        })

        self.assertNotEqual(three["title"], ten["title"])
        self.assertIn("국고채(3년)", three["title"])
        self.assertIn("국고채(10년)", ten["title"])

    def test_an_item_name_already_in_the_table_name_is_not_repeated(self):
        item = self._fetch({
            "STAT_NAME": "한국은행 기준금리", "ITEM_NAME1": "한국은행 기준금리",
            "ITEM_CODE1": "0101000", "DATA_VALUE": "2.50",
            "UNIT_NAME": "연%", "TIME": "20260822",
        })

        self.assertEqual("한국은행 기준금리", item["title"])

    def test_a_missing_item_name_falls_back_to_the_table(self):
        item = self._fetch({
            "STAT_NAME": "1.3.2.1. 시장금리(일별)", "ITEM_CODE1": "010200000",
            "DATA_VALUE": "2.88", "TIME": "20260822",
        })

        self.assertEqual("1.3.2.1. 시장금리(일별)", item["title"])


class EcosTwoDimensionSeriesTests(unittest.TestCase):
    """주요국제금리 is indexed on rate type and country; one code is not a series."""

    ROW = {
        "STAT_NAME": "9.1.6.1. 주요국제금리",
        "ITEM_NAME1": "장기금리", "ITEM_NAME2": "미국",
        "DATA_VALUE": "4.21", "UNIT_NAME": "%", "TIME": "202606",
    }

    def _fetch(self, **kwargs):
        client = EcosClient("key")
        with patch.object(
            EcosClient, "_get_json", return_value={"StatisticSearch": {"row": [self.ROW]}}
        ) as get_json:
            item = client.fetch_latest(
                "902Y023", "M", "IRLT", "202505", "202608",
                category="market", now=datetime(2026, 8, 22, tzinfo=timezone.utc),
                **kwargs,
            )
        return item, get_json.call_args[0][0]

    def test_the_second_item_code_reaches_the_request(self):
        _, url = self._fetch(item_code2="USA")

        self.assertTrue(url.endswith("/902Y023/M/202505/202608/IRLT/USA"), url)

    def test_a_series_needing_one_code_is_unchanged(self):
        _, url = self._fetch()

        self.assertTrue(url.endswith("/902Y023/M/202505/202608/IRLT"), url)

    def test_both_dimensions_appear_in_the_title(self):
        # 장기금리 alone would collide with every other country in the table.
        item, _ = self._fetch(item_code2="USA")

        self.assertIn("장기금리", item["title"])
        self.assertIn("미국", item["title"])


class EcosConfiguredSecondItemCodeTests(unittest.TestCase):
    def test_item_code2_from_the_config_is_passed_through(self):
        config = """version = 1
[ecos]
series = [
  { stat_code = "731Y001", cycle = "D", item_code = "0000001", category = "fx", currency = "USD" },
  { stat_code = "902Y023", cycle = "M", item_code = "IRLT", item_code2 = "USA", category = "market" }
]
"""
        item = {
            "category": "market", "title": "t", "summary": "s", "symbols": [],
            "source": {"name": "n", "url": "https://ecos.bok.or.kr/",
                       "published_at": "2026-08-22T00:00:00+00:00"},
        }
        with tempfile.TemporaryDirectory() as folder:
            config_path = Path(folder) / "official-research.toml"
            config_path.write_text(config, encoding="utf-8")
            env_path = Path(folder) / ".env"
            env_path.write_text("ECOS_API_KEY=k", encoding="utf-8")
            with patch.object(
                EcosClient, "fetch_latest", return_value=item
            ) as fetch_latest:
                collect_official_context(
                    config_path, env_path,
                    now=datetime(2026, 8, 22, tzinfo=timezone.utc),
                )

        calls = fetch_latest.call_args_list
        self.assertIsNone(calls[0].kwargs["item_code2"])
        self.assertEqual("USA", calls[1].kwargs["item_code2"])


class EcosSeriesMovementTests(unittest.TestCase):
    """A level with no direction is half an indicator."""

    def _fetch(self, rows, **kwargs):
        with patch.object(
            EcosClient, "_get_json", return_value={"StatisticSearch": {"row": rows}}
        ):
            return EcosClient("k").fetch_latest(
                "731Y001", "D", "0000001", "20260815", "20260822",
                now=datetime(2026, 8, 22, tzinfo=timezone.utc), **kwargs,
            )

    def _rows(self, *values):
        return [
            {"STAT_NAME": "환율", "TIME": f"2026081{index}", "DATA_VALUE": value,
             "UNIT_NAME": "원"}
            for index, value in enumerate(values, start=5)
        ]

    def test_reports_the_move_across_the_window_it_already_fetched(self):
        item = self._fetch(self._rows("1399", "1393"), category="fx", currency="USD")

        self.assertIn("20260815 대비 -6.00", item["summary"])
        self.assertEqual("-0.43", item["data"]["change_rate"])

    def test_a_single_reading_reports_no_move_rather_than_zero(self):
        item = self._fetch(self._rows("1393"), category="fx", currency="USD")

        self.assertNotIn("대비", item["summary"])
        self.assertNotIn("change_rate", item["data"])

    def test_an_unusable_earlier_value_is_not_turned_into_a_move(self):
        rows = self._rows("-", "1393")
        item = self._fetch(rows, category="fx", currency="USD")

        self.assertNotIn("대비", item["summary"])

    def test_a_rate_series_carries_its_move_in_the_summary(self):
        item = self._fetch(self._rows("2.80", "2.88"), category="market")

        self.assertIn("2.88", item["summary"])
        self.assertIn("+0.08", item["summary"])


if __name__ == "__main__":
    unittest.main()
