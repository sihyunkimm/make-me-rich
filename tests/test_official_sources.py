import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from make_me_rich.official_sources import (
    DartClient,
    EcosClient,
    OfficialDataError,
    SecClient,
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


class DartClientTests(unittest.TestCase):
    def test_converts_disclosure_to_filing_context(self):
        client = DartClient("secret-dart-key")
        client._get_json = Mock(
            return_value={
                "status": "000",
                "list": [
                    {
                        "corp_name": "삼성전자",
                        "report_nm": "주요사항보고서",
                        "rcept_no": "20260701000123",
                        "rcept_dt": "20260701",
                    }
                ],
            }
        )

        items = client.fetch_filings("00126380", "005930", "20260701", "20260701")

        self.assertEqual(1, len(items))
        self.assertEqual(["005930"], items[0]["symbols"])
        self.assertIn("20260701000123", items[0]["source"]["url"])
        self.assertNotIn("secret-dart-key", items[0]["source"]["url"])


class SecClientTests(unittest.TestCase):
    def test_converts_recent_submission_and_sets_user_agent(self):
        client = SecClient("make-me-rich test@example.com")
        client._get_json = Mock(
            return_value={
                "name": "Apple Inc.",
                "filings": {
                    "recent": {
                        "accessionNumber": ["0000320193-26-000001"],
                        "filingDate": ["2026-07-01"],
                        "form": ["8-K"],
                        "primaryDocument": ["aapl-20260701.htm"],
                    }
                },
            }
        )

        items = client.fetch_filings("0000320193", "AAPL", forms={"8-K"})

        self.assertEqual(1, len(items))
        self.assertEqual("filing", items[0]["category"])
        self.assertEqual(["AAPL"], items[0]["symbols"])
        self.assertIn("320193", items[0]["source"]["url"])
        headers = client._get_json.call_args.args[1]
        self.assertEqual("make-me-rich test@example.com", headers["User-Agent"])

    def test_spaces_requests_below_sec_fair_access_limit(self):
        clock = Mock(side_effect=[0.0, 0.0, 0.11])
        sleep = Mock()
        client = SecClient(
            "make-me-rich test@example.com",
            monotonic=clock,
            sleep=sleep,
        )
        client._get_json = Mock(
            return_value={
                "name": "Apple Inc.",
                "filings": {"recent": {}},
            }
        )

        client.fetch_filings("0000320193", "AAPL")
        client.fetch_filings("0000320193", "AAPL")

        sleep.assert_called_once_with(0.11)


class OfficialContextCollectorTests(unittest.TestCase):
    @patch("make_me_rich.official_sources.SecClient.fetch_filings")
    def test_collects_only_configured_official_sources(self, fetch_filings):
        fetch_filings.return_value = [
            {
                "category": "filing",
                "title": "Apple Inc. 8-K",
                "summary": "SEC EDGAR 8-K filing",
                "symbols": ["AAPL"],
                "source": {
                    "name": "U.S. SEC EDGAR",
                    "url": "https://www.sec.gov/Archives/example.htm",
                    "published_at": "2026-07-01T00:00:00+00:00",
                },
            }
        ]
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "official.toml"
            path.write_text(
                """
version = 1
[sec]
lookback_days = 3
companies = [
  { symbol = "AAPL", cik = "0000320193", forms = ["8-K"] }
]
""".strip(),
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {"SEC_USER_AGENT": "make-me-rich test@example.com"},
                clear=True,
            ):
                context = collect_official_context(
                    path,
                    Path("missing.env"),
                    now=datetime(2026, 7, 1, 3, tzinfo=timezone.utc),
                )

        self.assertEqual(1, len(context["items"]))
        self.assertEqual("AAPL", context["items"][0]["symbols"][0])
        fetch_filings.assert_called_once_with(
            "0000320193", "AAPL", forms={"8-K"}
        )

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

    @patch("make_me_rich.official_sources.SecClient.fetch_filings", return_value=[])
    def test_records_successful_no_filing_result(self, fetch_filings):
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "official.toml"
            path.write_text(
                'version = 1\n[sec]\ncompanies = [{ symbol = "AAPL", cik = "0000320193" }]',
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {"SEC_USER_AGENT": "make-me-rich test@example.com"},
                clear=True,
            ):
                context = collect_official_context(
                    path,
                    Path("missing.env"),
                    now=datetime(2026, 7, 1, 3, tzinfo=timezone.utc),
                )

        self.assertEqual(1, len(context["items"]))
        self.assertIn("공시 없음", context["items"][0]["summary"])


if __name__ == "__main__":
    unittest.main()
