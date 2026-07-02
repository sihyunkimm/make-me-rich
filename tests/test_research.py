import unittest
from datetime import datetime, timedelta, timezone

from make_me_rich.research import (
    ResearchContextError,
    ensure_research_context_fresh,
    validate_research_context,
)


def valid_context():
    return {
        "captured_at": "2026-07-01T09:00:00+09:00",
        "items": [
            {
                "category": "news",
                "title": "제목",
                "summary": "요약",
                "symbols": ["AAPL"],
                "source": {
                    "name": "source",
                    "url": "https://example.com/news",
                    "published_at": "2026-07-01T08:50:00+09:00",
                },
            }
        ],
    }


class ResearchContextTests(unittest.TestCase):
    def test_valid_context_passes(self):
        context = valid_context()
        self.assertIs(context, validate_research_context(context))

    def test_source_url_is_required(self):
        context = valid_context()
        context["items"][0]["source"]["url"] = "not-a-url"

        with self.assertRaisesRegex(ResearchContextError, "source.url"):
            validate_research_context(context)

    def test_timestamp_requires_timezone(self):
        context = valid_context()
        context["captured_at"] = "2026-07-01T09:00:00"

        with self.assertRaisesRegex(ResearchContextError, "시간대"):
            validate_research_context(context)

    def test_fx_data_requires_positive_numeric_value(self):
        context = valid_context()
        context["items"][0].update(
            {
                "category": "fx",
                "data": {
                    "value": "invalid",
                    "period": "20260701",
                    "currency": "USD",
                    "base_currency": "KRW",
                    "quote_unit": 1,
                },
            }
        )

        with self.assertRaisesRegex(ResearchContextError, "data.value"):
            validate_research_context(context)

    def test_stale_context_is_rejected(self):
        now = datetime(2026, 7, 1, 3, 0, tzinfo=timezone.utc)
        context = valid_context()
        context["captured_at"] = (now - timedelta(minutes=121)).isoformat()

        with self.assertRaisesRegex(ResearchContextError, "120분보다 오래"):
            ensure_research_context_fresh(context, 120, now)


if __name__ == "__main__":
    unittest.main()
