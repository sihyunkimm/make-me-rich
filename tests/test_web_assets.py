import re
import unittest
from pathlib import Path


WEB_ROOT = Path("src/make_me_rich/web")


class WebAssetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (WEB_ROOT / "index.html").read_text(encoding="utf-8")
        cls.script = (WEB_ROOT / "app.js").read_text(encoding="utf-8")

    def test_home_dashboard_precedes_detail_sections(self):
        self.assertLess(
            self.html.index('class="home-grid"'),
            self.html.index('class="workspace operation-section"'),
        )
        for element_id in (
            "allocation-chart",
            "asset-trend-chart",
            "approve-proposal",
            "approve-execution",
        ):
            self.assertEqual(1, self.html.count(f'id="{element_id}"'))

    def test_html_ids_are_unique_and_connected_to_script(self):
        ids = re.findall(r'id="([^"]+)"', self.html)
        self.assertEqual(len(ids), len(set(ids)))
        for element_id in (
            "allocation-chart",
            "allocation-legend",
            "asset-trend-chart",
            "trend-summary",
            "total-profit-loss",
            "profit-rate",
        ):
            self.assertIn(f'querySelector("#{element_id}")', self.script)


if __name__ == "__main__":
    unittest.main()
