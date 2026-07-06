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
            "run-analysis",
            "build-order-plan",
            "approve-portfolio-change",
            "overseas-currency-details",
            "account-action-feedback",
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
            "run-analysis",
            "build-order-plan",
            "approve-portfolio-change",
            "overseas-currency-details",
            "account-action-feedback",
        ):
            self.assertIn(f'querySelector("#{element_id}")', self.script)

    def test_analysis_button_uses_read_only_shadow_run_endpoint(self):
        self.assertIn('fetch("/api/operations/shadow-run"', self.script)
        handler = self.script[
            self.script.index('elements.runAnalysis.addEventListener("click"'):
            self.script.index("let resizeFrame")
        ]
        self.assertNotIn("/api/approvals", handler)
        self.assertNotIn("/api/execution-approvals", handler)

    def test_portfolio_change_uses_one_combined_approval_endpoint(self):
        self.assertIn('fetch("/api/portfolio-changes/approve"', self.script)
        self.assertNotIn('fetch("/api/approvals"', self.script)
        self.assertNotIn('fetch("/api/execution-approvals"', self.script)

    def test_order_plan_button_uses_preview_endpoint(self):
        self.assertIn('fetch("/api/order-plans/preview"', self.script)
        self.assertIn('elements.buildOrderPlan.dataset.action = "refresh"', self.script)
        self.assertIn('"새 주문 계획"', self.script)
        self.assertIn('fetch("/api/operations/shadow-run"', self.script)
        self.assertNotIn("이전 KIS 계좌총액", self.script)

    def test_asset_summary_uses_stable_nested_cards(self):
        self.assertIn('class="metric asset-summary"', self.html)
        self.assertIn('class="asset-split"', self.html)
        self.assertIn('class="metric performance-summary"', self.html)
        self.assertEqual("승인", re.search(
            r'id="approve-portfolio-change"[^>]*>([^<]+)', self.html
        ).group(1))

    def test_account_data_actions_are_grouped_with_collection_status(self):
        header = self.html[self.html.index('<header class="topbar">'):self.html.index("</header>")]
        status = self.html[
            self.html.index('<section class="status-line"'):
            self.html.index('<section class="metrics"')
        ]

        self.assertNotIn('id="sync-account"', header)
        self.assertNotIn('id="refresh"', header)
        self.assertIn('class="status-actions"', status)
        self.assertIn('id="sync-account"', status)
        self.assertIn('id="refresh"', status)
        self.assertLess(
            status.index('id="account-action-feedback"'),
            status.index('id="refresh"'),
        )

    def test_account_actions_show_progress_and_completion_time(self):
        self.assertIn('showAccountAction("화면 새로고침 중", "working")', self.script)
        self.assertIn("화면 새로고침 완료", self.script)
        self.assertIn('showAccountAction("계좌 동기화 진행 중", "working")', self.script)
        self.assertIn("계좌 동기화 완료", self.script)
        self.assertIn('toLocaleTimeString("ko-KR"', self.script)


if __name__ == "__main__":
    unittest.main()
