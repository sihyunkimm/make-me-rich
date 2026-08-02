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
            "build-order-plan",
            "ai-plan-request",
            "portfolio-plan-select",
            "approve-portfolio-change",
            "overseas-currency-details",
            "account-action-feedback",
            "plan-workflow-steps",
            "sync-feedback",
            "fixed-constraint-list",
        ):
            self.assertEqual(1, self.html.count(f'id="{element_id}"'))

    def test_planning_workflow_precedes_charts_in_visual_grid(self):
        styles = (WEB_ROOT / "styles.css").read_text(encoding="utf-8")
        self.assertIn('"allocation action action"\n    "risk trend trend"', styles)
        self.assertIn('"allocation"\n      "risk"\n      "action"', styles)

    def test_dashboard_panels_contain_long_dynamic_content(self):
        styles = (WEB_ROOT / "styles.css").read_text(encoding="utf-8")
        self.assertIn(".dashboard-panel > *", styles)
        self.assertIn("overflow-wrap: anywhere", styles)
        responsive = styles[styles.index("@media (max-width: 1180px)") :]
        self.assertIn(
            ".proposal-approval { align-items: stretch; flex-direction: column; }",
            responsive,
        )
        self.assertIn(
            ".proposal-approval .workflow-feedback { width: 100%; max-width: none; flex-basis: auto; }",
            responsive,
        )
        self.assertIn(".risk-policy-controls { grid-template-columns: 1fr; }", responsive)

    def test_paper_virtual_buying_power_is_not_presented_as_account_assets(self):
        self.assertIn("paper_virtual_buying_power_summary", self.script)
        self.assertIn("실제 잔고와 총자산에서는 제외", self.script)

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
            "build-order-plan",
            "portfolio-plan-select",
            "approve-portfolio-change",
            "overseas-currency-details",
            "account-action-feedback",
            "plan-workflow-steps",
            "sync-feedback",
            "fixed-constraint-list",
        ):
            self.assertIn(f'querySelector("#{element_id}")', self.script)

    def test_all_enforced_risk_settings_are_visible(self):
        for key in (
            "max_position_weight",
            "max_country_weight",
            "max_currency_weight",
            "min_cash_weight",
            "max_daily_turnover",
            "max_orders_per_trading_day",
            "max_quote_age_minutes",
            "require_fresh_quote",
            "require_source_attribution",
        ):
            self.assertIn(f'key: "{key}"', self.script)
        self.assertIn("안전 조건 보기", self.html)
        self.assertIn('<details class="fixed-constraints">', self.html)
        self.assertIn("fixed_constraints", self.script)
        self.assertNotRegex(
            self.script,
            r'max_orders_per_trading_day[^\n]+max:',
        )
        self.assertNotRegex(
            self.script,
            r'max_quote_age_minutes[^\n]+max:',
        )
        self.assertNotIn("max_daily_loss", self.script)
        self.assertNotIn("max_drawdown", self.script)
        self.assertNotIn("max_quote_age_seconds", self.script)
        self.assertIn('unit: "분"', self.script)

    def test_portfolio_change_uses_one_combined_approval_endpoint(self):
        self.assertIn('fetch("/api/portfolio-changes/approve"', self.script)
        self.assertNotIn('fetch("/api/approvals"', self.script)
        self.assertNotIn('fetch("/api/execution-approvals"', self.script)
        self.assertIn("executionApproval\n    && currentOrderPlan", self.script)
        self.assertIn('elements.approvePortfolioChange.textContent = "승인 중"', self.script)
        self.assertIn("const result = await response.json()", self.script)
        self.assertIn("시장별 정규장 전송 대기", self.script)
        self.assertIn("RISK_APPROVED", self.script)
        self.assertIn("KIS 전송 전 취소됐습니다", self.script)

    def test_plan_selector_keeps_approved_plan_and_allows_safe_replacement(self):
        self.assertIn('fetch("/api/portfolio-plans?limit=20"', self.script)
        self.assertIn("function selectPortfolioPlan(options, latestAnalysis, orders)", self.script)
        self.assertIn('"새 계획 · 미승인"', self.script)
        self.assertIn("승인됨 · 정규장 대기", self.script)
        self.assertIn('"대기 계획 교체 승인"', self.script)
        self.assertIn("KIS 미전송 대기 주문은 취소", self.script)
        self.assertIn("result.superseded_order_count", self.script)

    def test_expired_plan_is_not_presented_as_approvable_after_account_sync(self):
        self.assertIn("승인 가능한 계획 없음 · 새 계획 생성 필요", self.script)
        self.assertIn("다시 승인할 수 없습니다. 새 계획을 생성해 주세요", self.script)
        self.assertIn("기존 계획은 계좌 기준 시간이 만료됐거나 이미 종료", self.script)
        self.assertNotIn(
            "보유 종목이 그대로면 이 목표 수량을 최신 잔고로 다시 계산해 승인",
            self.script,
        )
        stale_branch = self.script[
            self.script.index("if (isPlanContextStale(analysis, snapshot))"):
            self.script.index("if (currentOrderPlan?.status === \"BLOCKED\")")
        ]
        self.assertNotIn("disabled = false", stale_branch)
        self.assertNotIn("dataset.analysisId", stale_branch)

    def test_order_plan_button_uses_preview_endpoint(self):
        self.assertIn('fetch("/api/order-plans/preview"', self.script)
        self.assertIn('elements.buildOrderPlan.dataset.action = "refresh"', self.script)
        self.assertIn('"계획 생성"', self.script)
        self.assertIn('fetch("/api/operations/shadow-run"', self.script)
        self.assertNotIn("이전 KIS 계좌총액", self.script)

    def test_plan_generation_button_turns_into_same_button_cancel_action(self):
        self.assertNotIn('id="cancel-order-plan"', self.html)
        self.assertNotIn("elements.cancelOrderPlan", self.script)
        self.assertNotIn('"생성 중"', self.script)
        self.assertIn('dataset.action = "cancel"', self.script)
        self.assertIn('textContent = "생성 취소"', self.script)
        self.assertIn("async function cancelPlanGeneration()", self.script)
        self.assertIn('fetch("/api/operations/shadow-run/cancel"', self.script)
        self.assertIn(
            'if (elements.buildOrderPlan.dataset.action === "cancel")',
            self.script,
        )

    def test_asset_summary_uses_stable_nested_cards(self):
        self.assertIn('class="account-overview"', self.html)
        self.assertIn('class="overview-item total-overview"', self.html)
        self.assertIn('class="overview-item performance-overview"', self.html)
        self.assertNotIn('class="asset-card', self.html)
        self.assertEqual("승인", re.search(
            r'id="approve-portfolio-change"[^>]*>([^<]+)', self.html
        ).group(1))

    def test_allocation_chart_uses_cash_and_individual_positions(self):
        self.assertIn("function allocationItems(snapshot)", self.script)
        self.assertIn('label: "현금·예수금"', self.script)
        self.assertIn("const total = Number(snapshot.total_evaluation_amount || 0) || itemTotal", self.script)
        self.assertIn("const calculatedCash = reportedTotal - positionTotal", self.script)
        self.assertIn("context.fillText(money(total), centerX, centerY + 18)", self.script)
        self.assertIn("position.krw_evaluation_amount", self.script)
        self.assertNotIn('label: "국내", value: Number(snapshot.domestic_evaluation_amount', self.script)

    def test_order_plan_uses_plain_language_status(self):
        self.assertIn('blocked ? "주문 보류" : "주문 준비안"', self.script)
        self.assertIn('placeholder="시간/일"', self.html)
        self.assertIn('"UNKNOWN", "REJECTED"', self.script)
        self.assertIn(
            "if (orderPlan && executionApproval?.order_plan_id === orderPlan.id && !needsAttention)",
            self.script,
        )
        self.assertIn("plan?.foreign_funding", self.script)
        self.assertIn("function foreignExchangeRequirement(plan)", self.script)
        self.assertIn("item.required_amount", self.script)
        self.assertIn("item.available_amount", self.script)
        self.assertIn("item.shortfall_amount", self.script)
        self.assertIn("foreignExchangeRequirement(currentOrderPlan.plan)", self.script)
        self.assertIn("foreignExchangeRequirement(result.plan)", self.script)
        self.assertIn("foreignExchangeRequirement(result.order_plan?.plan)", self.script)
        self.assertIn("AWAITING_FX", self.script)
        self.assertIn("같은 계획을 승인해 주세요", self.script)
        self.assertIn("새 수량 계획 필요", self.script)
        self.assertIn("이전 비중 제안 또는 목표 수량", self.script)
        self.assertIn("주당 가격 변동 허용", self.script)
        self.assertIn("AI 허용", self.script)

    def test_account_sync_is_in_asset_summary_without_refresh_row(self):
        header = self.html[self.html.index('<header class="topbar">'):self.html.index("</header>")]
        asset_summary = self.html[
            self.html.index('<article class="account-overview"'):
            self.html.index('</section>\n\n    <section class="home-grid"')
        ]

        self.assertNotIn('id="sync-account"', header)
        self.assertNotIn('class="status-line"', self.html)
        self.assertNotIn('id="refresh"', self.html)
        self.assertIn('id="sync-account"', asset_summary)
        self.assertIn('id="sync-feedback"', asset_summary)

    def test_account_sync_shows_progress_and_completion_time(self):
        self.assertNotIn("elements.refresh", self.script)
        self.assertIn('showSyncFeedback("동기화 중", "working")', self.script)
        self.assertIn("showSyncFeedback(`완료 · ${actionTime()}`", self.script)
        self.assertIn('toLocaleTimeString("ko-KR"', self.script)

    def test_new_order_plan_shows_one_place_workflow_progress(self):
        for stage in ("ollama", "account", "research", "analysis", "plan"):
            self.assertIn(f'data-step="{stage}"', self.html)
        proposal = self.html[
            self.html.index('<div class="proposal-approval">'):
            self.html.index('<div class="action-risk">')
        ]
        self.assertIn('id="plan-workflow-steps"', proposal)
        self.assertLess(
            proposal.index('id="plan-workflow-steps"'),
            proposal.index('id="build-order-plan"'),
        )
        handler = self.script[
            self.script.index('elements.buildOrderPlan.addEventListener("click"'):
            self.script.index('elements.approvePortfolioChange.addEventListener("click"')
        ]
        self.assertIn('fetch("/api/operations/shadow-run"', handler)
        self.assertIn("await cancelPlanGeneration()", handler)
        self.assertIn("user_request: elements.aiPlanRequest.value.trim()", handler)
        self.assertIn('showAccountAction("계획 생성 · Ollama 확인 중"', handler)
        self.assertIn("await saveRiskPolicy(riskPolicyValues)", handler)
        self.assertNotIn('fetch("/api/account/sync"', handler)
        self.assertIn("starting_ollama", self.script)
        self.assertIn("revising_analysis", self.script)
        self.assertIn("waiting_ai_retry", self.script)
        self.assertIn("AI 응답이 제한 시간을 넘겼어요", self.script)
        self.assertIn("latest.error", self.script)
        self.assertIn("진행 상태 연결이 잠시 끊겼어요", self.script)
        self.assertIn("주문 계획 중단", self.script)
        self.assertIn("주문 계획 미생성", self.script)
        self.assertIn("AI가 기본 설정으로도 실행 가능한 포트폴리오", self.script)
        self.assertIn('elements.operationStatus.textContent = "검토 필요"', self.script)
        self.assertIn("risk,\n      analysis,", self.script)
        self.assertIn("friendlyOperationError", self.script)
        self.assertIn("계획 생성 완료 · 환전 필요", self.script)
        self.assertIn("유효한 계좌와 자료는 다음 생성 때 재사용", self.script)
        self.assertNotIn("config/schedule.toml 파일이 필요합니다", self.script)

    def test_default_screen_hides_operator_diagnostics(self):
        for element_id in (
            "operation-meta",
            "operation-history",
            "analysis-history",
            "history",
            "audit-history",
        ):
            self.assertNotIn(f'id="{element_id}"', self.html)
        for endpoint in (
            'fetch("/api/analyses?limit=20"',
            'fetch("/api/audit?limit=50"',
            'fetch("/api/operations?limit=20"',
        ):
            self.assertNotIn(endpoint, self.script)
        self.assertNotIn("policy_hash", self.script)
        self.assertNotIn("계획 #", self.script)
        self.assertNotIn("승인 #", self.script)
        self.assertNotIn("const commandLabels", self.script)
        self.assertIn("const completionLabels", self.script)
        self.assertIn('evaluation.passed ? "통과" : "확인 필요"', self.script)


if __name__ == "__main__":
    unittest.main()
