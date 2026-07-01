import unittest
from datetime import datetime, timezone
from unittest.mock import Mock

from make_me_rich.official_sources import DartClient, EcosClient, SecClient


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
            now=datetime(2026, 7, 1, 3, tzinfo=timezone.utc),
        )

        self.assertEqual("fx", item["category"])
        self.assertIn("1380.5", item["summary"])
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


if __name__ == "__main__":
    unittest.main()
