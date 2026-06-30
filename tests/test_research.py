import unittest

from make_me_rich.research import ResearchContextError, validate_research_context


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


if __name__ == "__main__":
    unittest.main()
