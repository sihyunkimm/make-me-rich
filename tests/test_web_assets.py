import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


WEB_ROOT = Path("src/make_me_rich/web")


class WebAssetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (WEB_ROOT / "index.html").read_text(encoding="utf-8")
        cls.script = (WEB_ROOT / "app.js").read_text(encoding="utf-8")
        cls.styles = (WEB_ROOT / "styles.css").read_text(encoding="utf-8")

    def test_every_tab_has_a_matching_panel(self):
        buttons = re.findall(r'tab-button[^>]*data-panel="(\w+)"', self.html)
        panels = re.findall(r'class="tab-panel" data-panel="(\w+)"', self.html)

        self.assertEqual(["home", "holdings", "orders", "analysis", "settings"], buttons)
        self.assertEqual(buttons, panels)

    def test_home_is_the_first_panel_and_controls_appear_once(self):
        self.assertLess(
            self.html.index('data-panel="home"'),
            self.html.index('data-panel="holdings"'),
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

    def test_tabs_swipe_horizontally_with_native_snapping(self):
        styles = (WEB_ROOT / "styles.css").read_text(encoding="utf-8")
        self.assertIn("scroll-snap-type: x mandatory", styles)
        self.assertIn("scroll-snap-align: start", styles)
        self.assertIn("flex: 0 0 100%", styles)
        # A tab press and a swipe must be the same scroll, not two code paths.
        self.assertIn("tabTrack.scrollLeft = target.offsetLeft", self.script)
        self.assertIn('tabTrack.addEventListener("scroll"', self.script)
        # Mandatory snapping cancels a programmatic smooth scroll, which left
        # tab presses doing nothing at all, so the jump must stay unanimated.
        self.assertNotIn('behavior: "smooth"', self.script)

    def test_dashboard_panels_contain_long_dynamic_content(self):
        self.assertIn(".card > *", self.styles)
        self.assertIn("overflow-wrap: anywhere", self.styles)
        responsive = self.styles[self.styles.index("@media (max-width: 1180px)") :]
        self.assertIn(".risk-policy-controls { grid-template-columns: 1fr; }", responsive)

    def test_approval_controls_stack_instead_of_competing_for_one_row(self):
        block = re.search(
            r"^\.proposal-approval \{(.*?)\}", self.styles, re.S | re.M
        ).group(1)
        # Plan picker, status, progress and buttons used to share a flex row and
        # squeezed each other; each gets its own row now, at every width.
        self.assertIn("display: grid", block)
        self.assertNotIn("flex", block)
        buttons = re.search(
            r"^\.proposal-approval button \{([^}]*)\}", self.styles, re.M
        ).group(1)
        # "승인 완료" used to break across two lines inside the pill, and the two
        # buttons sat at different heights next to each other.
        self.assertIn("white-space: nowrap", buttons)
        self.assertIn("min-height", buttons)

    def test_the_plan_picker_cannot_outgrow_its_card(self):
        """A select is as wide as its longest option, a plan label carries a
        status and a timestamp, and .action-panel clips its overflow - so the
        picker ran off the right edge of the card on a phone."""
        select = re.search(
            r"^\.plan-selection select \{([^}]*)\}", self.styles, re.M
        ).group(1)

        self.assertIn("width: 100%", select)
        self.assertIn("min-width: 0", select)

    def test_approval_status_shows_whether_it_needs_attention(self):
        for state in ("warning", "success", "error"):
            self.assertIn(f'#approval-status[data-state="{state}"]', self.styles)
        # A stale tone must not stick to an unrelated message on the next render.
        self.assertIn('elements.approvalStatus.dataset.state = "";', self.script)
        self.assertIn('elements.approvalStatus.dataset.state = "warning";', self.script)

    def test_orders_needing_a_person_are_findable_in_the_list(self):
        # The approval panel sends the user to the orders tab; an unresolved
        # order that looks like every other row makes that a dead end.
        self.assertIn(
            'const ATTENTION_ORDER_STATES = new Set(["UNKNOWN", "REJECTED"]);',
            self.script,
        )
        self.assertIn('item.classList.add("order-attention")', self.script)
        self.assertIn("확인 필요 ${attention.length}건", self.script)
        self.assertIn(".order-history li.order-attention", self.styles)
        self.assertIn(".order-history li .order-note", self.styles)

    def test_an_unresolved_order_says_what_happened_to_it(self):
        note = re.search(
            r"^function attentionNote\(.*?^}", self.script, re.S | re.M
        ).group(0)
        # The note has to name the action that actually resolves the order.
        self.assertIn("체결 동기화", note)
        self.assertIn('order.state === "REJECTED"', note)

    def test_settling_a_stuck_order_is_reported_as_progress(self):
        body = re.search(
            r"^function reconcileSummary\(.*?^}", self.script, re.S | re.M
        ).group(0)
        # An UNKNOWN order counts as active but never as matched, so the old
        # "0/1건 대조" called the fix a failure.
        self.assertIn("closed_unknown_count", body)
        self.assertIn("adopted_unknown_count", body)
        self.assertIn("active_order_count || 0) - settled", body)
        self.assertNotIn(
            "`${result.matched_order_count}/${result.active_order_count}건 대조`",
            self.script,
        )

    def test_the_status_names_the_order_it_wants_checked(self):
        self.assertIn("주문 확인 필요 ${failedOrders.length}건 (${names})", self.script)

    def test_order_rows_do_not_repeat_the_share_unit(self):
        # This read "0주 / 5주주".
        self.assertNotIn("quantity(order.quantity)}주", self.script)
        self.assertIn(
            "`${number.format(fill)} / ${number.format(Number(order.quantity || 0))}`",
            self.script,
        )

    def test_html_ids_are_unique_and_connected_to_script(self):
        ids = re.findall(r'id="([^"]+)"', self.html)
        self.assertEqual(len(ids), len(set(ids)))
        for element_id in (
            "allocation-chart",
            "allocation-legend",
            "asset-trend-chart",
            "trend-summary",
            "return-chart",
            "return-summary",
            "change-chart",
            "change-summary",
            "chart-tooltip",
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
        self.assertIn("`승인됨 · ${orderOutcomeLabel(planOrders)}`", self.script)
        self.assertIn('"대기 계획 교체 승인"', self.script)
        self.assertIn("KIS 미전송 대기 주문은 취소", self.script)
        self.assertIn("result.superseded_order_count", self.script)

    def _function_source(self, name):
        """The real body of one app.js function, to run under node."""
        return re.search(
            r"^function %s\(.*?^\}" % name, self.script, re.S | re.M
        ).group(0)

    def _run_order_plan_totals(self, orders):
        """Run the real orderAmount/orderPlanTotals against stubs."""
        node = shutil.which("node")
        if node is None:
            self.skipTest("node를 찾을 수 없어 주문 금액 계산을 실행하지 못했습니다.")
        amount = re.search(
            r"^const orderAmount = \(order\) =>\n.*?;\n", self.script, re.S | re.M
        ).group(0)
        totals = "\n".join(
            self._function_source(name)
            for name in ("tradeTotals", "orderPlanTotals")
        )
        program = """
const wonFormat = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 0 });
const money = (value) => `${wonFormat.format(Number(value || 0))}원`;
%s
%s
const orders = %s;
console.log(JSON.stringify({
  amounts: orders.map(orderAmount),
  totals: orderPlanTotals(orders),
}));
""" % (amount, totals, json.dumps(orders))
        result = subprocess.run(
            [node, "-e", program],
            capture_output=True, text=True, encoding="utf-8", check=True,
        )
        return json.loads(result.stdout)

    def _run_proposal_amounts(self, allocations, positions):
        """Run the real allocationTrade/proposalRows/tradeTotals against stubs."""
        node = shutil.which("node")
        if node is None:
            self.skipTest("node를 찾을 수 없어 목표 금액 계산을 실행하지 못했습니다.")
        sources = [
            self._function_source(name)
            for name in ("tradeTotals", "allocationTrade", "proposalRows")
        ]
        program = """
const wonFormat = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 0 });
const money = (value) => `${wonFormat.format(Number(value || 0))}원`;
%s
const positions = new Map(%s.map((p) => [p.pdno, p]));
let buy = 0;
let sell = 0;
const rows = proposalRows(%s, positions).map((allocation) => {
  const trade = allocationTrade(
    allocation.target_quantity, positions.get(allocation.symbol)
  );
  if (trade && trade.delta > 0) buy += trade.amount;
  if (trade && trade.delta <= 0) sell += trade.amount;
  return { symbol: allocation.symbol, rationale: allocation.rationale, trade };
});
console.log(JSON.stringify({ rows, totals: tradeTotals(buy, sell) }));
""" % ("\n".join(sources), json.dumps(positions), json.dumps(allocations))
        result = subprocess.run(
            [node, "-e", program],
            capture_output=True, text=True, encoding="utf-8", check=True,
        )
        return json.loads(result.stdout)

    def test_a_target_says_how_much_won_it_buys_or_sells(self):
        # A share count alone left the reader multiplying by the quote by hand
        # to see what the proposal actually spends.
        result = self._run_proposal_amounts(
            [
                {"symbol": "005930", "target_quantity": 6},
                {"symbol": "035420", "target_quantity": 1},
                {"symbol": "035720", "target_quantity": 4},
            ],
            [
                {"pdno": "005930", "hldg_qty": "2", "market_data": {"price": "70000"}},
                {"pdno": "035420", "hldg_qty": "3", "market_data": {"price": "222000"}},
                {"pdno": "035720", "hldg_qty": "4", "market_data": {"price": "35800"}},
            ],
        )

        trades = {row["symbol"]: row["trade"] for row in result["rows"]}
        self.assertEqual({"delta": 4, "amount": 280000}, trades["005930"])
        self.assertEqual({"delta": -2, "amount": 444000}, trades["035420"])
        self.assertEqual({"delta": 0, "amount": 0}, trades["035720"])
        self.assertIn("총 매수 280,000원", result["totals"])
        self.assertIn("총 매도 444,000원", result["totals"])
        self.assertIn("순매도 164,000원", result["totals"])

    def test_a_holding_the_proposal_drops_is_counted_as_a_sale(self):
        # It is sold off entirely, and it is invisible in the allocations, so
        # without a row of its own the sell total misses it.
        result = self._run_proposal_amounts(
            [{"symbol": "005930", "target_quantity": 1}],
            [
                {"pdno": "005930", "hldg_qty": "1", "market_data": {"price": "70000"}},
                {
                    "pdno": "000660",
                    "hldg_qty": "3",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "200000"},
                },
            ],
        )

        dropped = [row for row in result["rows"] if row["symbol"] == "000660"]
        self.assertEqual(1, len(dropped))
        self.assertEqual(-3, dropped[0]["trade"]["delta"])
        self.assertIn("전량 매도", dropped[0]["rationale"])
        self.assertEqual("총 매도 600,000원", result["totals"])

    def test_a_target_without_a_quote_carries_no_amount(self):
        result = self._run_proposal_amounts(
            [{"symbol": "005930", "target_quantity": 6}],
            [{"pdno": "005930", "hldg_qty": "2", "market_data": {}}],
        )

        self.assertIsNone(result["rows"][0]["trade"])
        self.assertEqual("", result["totals"])

    def test_an_overseas_target_is_priced_in_won(self):
        result = self._run_proposal_amounts(
            [{"symbol": "AAPL", "target_quantity": 2}],
            [
                {
                    "pdno": "AAPL",
                    "hldg_qty": "0",
                    "market_data": {"price": "300", "base_price": "410000"},
                }
            ],
        )

        self.assertEqual(820000, result["rows"][0]["trade"]["amount"])

    def test_each_order_says_how_much_won_it_moves(self):
        # A plan of share counts alone made the reader multiply by hand to see
        # what it costs.
        result = self._run_order_plan_totals([
            {"side": "SELL", "quantity": 1, "base_price": "281500"},
            {"side": "BUY", "quantity": 5, "base_price": "222000"},
            {"side": "BUY", "quantity": 11, "base_price": "35800"},
        ])

        self.assertEqual([281500, 1110000, 393800], result["amounts"])
        self.assertIn("총 매수 1,503,800원", result["totals"])
        self.assertIn("총 매도 281,500원", result["totals"])
        self.assertIn("순매수 1,222,300원", result["totals"])

    def test_a_one_sided_plan_states_only_that_side(self):
        result = self._run_order_plan_totals([
            {"side": "BUY", "quantity": 2, "base_price": "100000"},
        ])

        self.assertEqual("총 매수 200,000원", result["totals"])

    def test_selling_more_than_it_buys_reads_as_a_net_sale(self):
        result = self._run_order_plan_totals([
            {"side": "SELL", "quantity": 10, "base_price": "100000"},
            {"side": "BUY", "quantity": 1, "base_price": "100000"},
        ])

        self.assertIn("순매도 900,000원", result["totals"])

    def test_a_plan_with_no_orders_states_no_total(self):
        self.assertEqual("", self._run_order_plan_totals([])["totals"])

    def _run_position_cap_note(self, snapshot, caps):
        """Run the real positionCapNote against stubs.

        A low per-symbol cap is also a floor on how many holdings a plan needs,
        and the app only said so after a request had already failed. The number
        follows from the cap and the deposit, so the settings screen computes
        it - which makes it arithmetic worth running rather than reading.
        """
        node = shutil.which("node")
        if node is None:
            self.skipTest("node를 찾을 수 없어 종목 수 안내를 실행하지 못했습니다.")
        body = re.search(
            r"^function positionCapNote\(.*?^}", self.script, re.S | re.M
        ).group(0)
        program = """
const wonFormat = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 0 });
const money = (value) => `${wonFormat.format(Number(value || 0))}원`;
let planSnapshot = %s;
%s
console.log(JSON.stringify(%s.map(positionCapNote)));
""" % (json.dumps(snapshot), body, json.dumps(caps))
        result = subprocess.run(
            [node, "-e", program],
            capture_output=True, text=True, encoding="utf-8", check=True,
        )
        return json.loads(result.stdout)

    def test_the_cap_setting_says_how_many_holdings_it_will_need(self):
        # 10% of 13,049,679 is 1,304,968 per symbol, so spending the whole
        # 9,714,960 deposit takes eight of them. This is the same arithmetic the
        # retry feedback does, moved to where the value is chosen.
        notes = self._run_position_cap_note(
            {
                "total_evaluation_amount": 13049679,
                "cash_evaluation_amount": 9714960,
            },
            [0.10, 0.20],
        )

        self.assertIn("1,304,968원", notes[0])
        self.assertIn("8종목", notes[0])
        # Doubling the cap halves the holdings the same deposit needs.
        self.assertIn("4종목", notes[1])

    def test_a_cap_that_limits_nothing_says_nothing(self):
        notes = self._run_position_cap_note(
            {
                "total_evaluation_amount": 13049679,
                "cash_evaluation_amount": 9714960,
            },
            [1.0, 0],
        )

        self.assertEqual(["", ""], notes)

    def test_an_account_without_a_deposit_still_names_the_amount(self):
        notes = self._run_position_cap_note(
            {"total_evaluation_amount": 13049679, "cash_evaluation_amount": 0},
            [0.10],
        )

        self.assertIn("1,304,968원", notes[0])
        # With nothing to spend there is no holding count to state.
        self.assertNotIn("필요합니다", notes[0])

    def _run_plan_selection(self, steps):
        """Drive the real selectPortfolioPlan through a sequence of polls.

        It reads and writes two module-scope variables and touches the DOM, so
        it is run in node against stubs rather than asserted on as source text.
        """
        node = shutil.which("node")
        if node is None:
            self.skipTest("node를 찾을 수 없어 계획 선택 로직을 실행하지 못했습니다.")
        body = re.search(
            r"^function selectPortfolioPlan\(.*?^}", self.script, re.S | re.M
        ).group(0)
        program = """
let selectedPortfolioAnalysisId = null;
let newestPortfolioAnalysisId = null;
const elements = { portfolioPlanSelect: {
  replaceChildren() {}, append() {}, set disabled(v) {},
} };
const document = { createElement: () => ({ set textContent(v) {}, value: "", selected: false }) };
const portfolioPlanLabel = () => "label";
%s
const out = [];
for (const step of %s) {
  if (step.pick !== undefined) { selectedPortfolioAnalysisId = step.pick; }
  const options = step.options.map((id) => ({ analysis: { id } }));
  const latest = step.latest === null ? null : { id: step.latest };
  const chosen = selectPortfolioPlan(options, latest, []);
  out.push(chosen ? chosen.analysis.id : null);
}
console.log(JSON.stringify(out));
""" % (body, json.dumps(steps))
        result = subprocess.run(
            [node, "-e", program],
            capture_output=True, text=True, encoding="utf-8", check=True,
        )
        return json.loads(result.stdout)

    def test_a_finished_plan_becomes_the_selected_one(self):
        # It becomes the latest analysis a poll before it becomes an approvable
        # option; claiming it as handled at that first sighting left the
        # selector pinned to the previous plan permanently.
        selected = self._run_plan_selection([
            {"options": [10], "latest": 10},
            {"options": [10], "latest": 11},
            {"options": [11, 10], "latest": 11},
        ])

        self.assertEqual([10, 10, 11], selected)

    def test_intermediate_analyses_during_generation_do_not_switch_it(self):
        selected = self._run_plan_selection([
            {"options": [10], "latest": 10},
            {"options": [10], "latest": 11},
            {"options": [10], "latest": 12},
            {"options": [13, 10], "latest": 13},
        ])

        self.assertEqual([10, 10, 10, 13], selected)

    def test_a_plan_the_user_picked_is_not_overridden(self):
        selected = self._run_plan_selection([
            {"options": [11, 10], "latest": 11},
            {"options": [11, 10], "latest": 11, "pick": 10},
            {"options": [11, 10], "latest": 11},
        ])

        self.assertEqual([11, 10, 10], selected)

    def test_an_unapprovable_newest_plan_does_not_empty_the_selector(self):
        selected = self._run_plan_selection([
            {"options": [10], "latest": 11},
            {"options": [10], "latest": 11},
        ])

        self.assertEqual([10, 10], selected)

    def test_expired_plan_is_not_presented_as_approvable_after_account_sync(self):
        self.assertIn("승인 가능한 계획 없음 · 새 계획 생성 필요", self.script)
        self.assertIn("기존 계획 만료 또는 종료됨. 새 계획 생성 필요.", self.script)
        self.assertNotIn(
            "보유 종목이 그대로면 이 목표 수량을 최신 잔고로 다시 계산해 승인",
            self.script,
        )
        # The page must not decide approvability on its own: it said no
        # whenever the plan's snapshot was not the newest, while the server
        # would have rebuilt the draft against that newer snapshot.
        self.assertNotIn("isPlanContextStale", self.script)
        blocked_branch = self.script[
            self.script.index("if (unapprovableReason)"):
            self.script.index("if (currentOrderPlan?.status === \"BLOCKED\")")
        ]
        self.assertNotIn("disabled = false", blocked_branch)
        self.assertNotIn("dataset.analysisId", blocked_branch)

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
        self.assertIn("function allocationBreakdown(snapshot)", self.script)
        self.assertIn('label: "현금·예수금"', self.script)
        self.assertRegex(self.script, r"context\.fillText\(amount, centerX, centerY")
        # Overseas holdings must be charted on their KRW valuation so they
        # compare against domestic ones instead of dropping out.
        self.assertIn("position.krw_evaluation_amount", self.script)
        self.assertNotIn('label: "국내", value: Number(snapshot.domestic_evaluation_amount', self.script)

    def test_centre_label_shrinks_to_fit_the_donut_hole(self):
        # A long amount drawn at a fixed size spilled out over the ring.
        self.assertIn("const holeWidth", self.script)
        self.assertIn("context.measureText(amount).width <= holeWidth", self.script)

    def test_allocation_chart_never_silently_drops_a_holding(self):
        # A holding that cannot be valued has to be reported, not omitted.
        self.assertIn("unvalued.push(", self.script)
        self.assertIn("breakdown.unvalued", self.script)
        self.assertIn("평가 확인 중", self.script)

    def test_allocation_chart_totals_only_what_it_draws(self):
        # Using the account total as the denominator would leave the ring
        # unfilled whenever a position is missing a valuation.
        self.assertIn("const total = breakdown.total", self.script)

    def _run_order_outcome(self, states):
        """Run the real orderOutcomeLabel against a plan's order states."""
        node = shutil.which("node")
        if node is None:
            self.skipTest("node를 찾을 수 없어 주문 결과 요약을 실행하지 못했습니다.")
        program = """
%s
console.log(orderOutcomeLabel(%s));
""" % (
            self._function_source("orderOutcomeLabel"),
            json.dumps([{"state": state} for state in states]),
        )
        result = subprocess.run(
            [node, "-e", program],
            capture_output=True, text=True, encoding="utf-8", check=True,
        )
        return result.stdout.strip()

    def test_an_approved_plan_reports_where_its_orders_ended_up(self):
        """The card said "KIS 주문 미전송" for every approved plan, which was
        only ever true while the orders were still waiting - and this card is
        now the record of past approvals too."""
        self.assertEqual("체결 2건 · 취소 3건", self._run_order_outcome(
            ["FILLED", "FILLED", "CANCELED", "CANCELED", "CANCELED"]
        ))
        self.assertEqual(
            "정규장 대기 1건", self._run_order_outcome(["RISK_APPROVED"])
        )
        self.assertEqual("KIS 주문 미전송", self._run_order_outcome([]))

    def test_order_plan_uses_plain_language_status(self):
        # Source checks: this card writes into the DOM and there is no jsdom
        # here, so the outcome summary can only be caught at the call site.
        approved_status = re.search(
            r"elements\.executionApprovalStatus\.textContent = \[.*?\]",
            self.script,
            re.S,
        ).group(0)
        self.assertIn("orderOutcomeLabel(planOrders)", approved_status)
        self.assertIn('blocked ? "주문 보류"', self.script)
        self.assertIn("승인 완료", self.script)
        self.assertIn("새 수량 계획 필요", self.script)
        self.assertIn("목표 수량이 빠진 제안은 주문으로 만들지 않음", self.script)
        self.assertIn("주당 가격 변동 허용", self.script)
        self.assertIn("AI 허용", self.script)

    def test_account_sync_is_in_asset_summary_without_refresh_row(self):
        header = self.html[self.html.index('<header class="topbar">'):self.html.index("</header>")]
        asset_summary = self.html[
            self.html.index('<article class="account-overview"'):
            self.html.index('<nav class="tab-bar"')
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
        self.assertIn("AI 응답 시간 초과", self.script)
        self.assertIn("latest.error", self.script)
        self.assertIn("진행 상태 연결 끊김", self.script)
        self.assertIn("주문 계획 중단", self.script)
        self.assertIn("주문 계획 미생성", self.script)
        self.assertIn("실행 가능한 포트폴리오 생성 실패", self.script)
        self.assertIn('elements.operationStatus.textContent = "검토 필요"', self.script)
        self.assertIn("risk,\n      analysis,", self.script)
        self.assertIn("friendlyOperationError", self.script)
        self.assertIn("계좌와 자료는 다음 생성에 재사용", self.script)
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

    def _friendly_error(self, message):
        """Run the real friendlyOperationError, which is a chain of substring tests.

        Asserting on its source text would pass for a branch that never fires.
        """
        node = shutil.which("node")
        if node is None:
            self.skipTest("node를 찾을 수 없어 오류 문구 변환을 실행하지 못했습니다.")
        table = re.search(
            r"^const OPERATION_ERROR_RULES = \[.*?^\];", self.script, re.S | re.M
        ).group(0)
        body = re.search(
            r"^const friendlyOperationError = .*?^};", self.script, re.S | re.M
        ).group(0)
        call = f"friendlyOperationError({json.dumps(message)})"
        program = f"{table}\n{body}\nconsole.log(JSON.stringify({call}))"
        result = subprocess.run(
            [node, "-e", program],
            capture_output=True, text=True, encoding="utf-8", check=True,
        )
        return json.loads(result.stdout)

    def test_an_ai_directed_retry_instruction_never_reaches_the_screen(self):
        # The exception text doubles as format_feedback for the model, so it ends
        # with an order aimed at the model, not at the person reading it.
        raw = (
            "모든 목표 수량이 현재 보유 수량과 모두 같습니다. "
            "허용 후보와 시세를 사용해 실제 수량 변경이 있는 새 제안을 작성하세요."
        )

        shown = self._friendly_error(raw)

        self.assertNotIn("작성하세요", shown)
        self.assertNotIn("허용 후보", shown)
        self.assertIn("보유 수량", shown)

    def test_an_unrecognised_error_is_still_shown_rather_than_swallowed(self):
        self.assertEqual("디스크가 가득 찼습니다.", self._friendly_error("디스크가 가득 찼습니다."))

    #: Error text this dashboard has actually put on screen, taken from the
    #: distinct values of operation_runs.error. Each one is worded for whoever
    #: has to fix it — a retry order aimed at the model, a library message in
    #: English, or the risk engine's whole violation list — so none of it should
    #: survive to the user unchanged.
    ERRORS_SEEN_BY_USERS = [
        "SPY 시장 또는 통화가 계좌 정보와 다릅니다.",
        "Ollama가 유효한 분석 JSON을 반환하지 않았습니다.",
        "Ollama 분석 proposal 비중 형식이 올바르지 않습니다.",
        "AI 제안이 리스크 검사를 통과하지 못해 주문 계획을 준비하지 못했습니다.",
        "허용된 투자 후보가 아닌 제안입니다: KRW 단기채 ETF",
        "목표 포트폴리오에 종목이 중복됐습니다: V",
        "목표 비중과 현금 비중의 합이 100%가 아닙니다.",
        "모든 목표 수량이 현재 보유 수량과 모두 같습니다. "
        "허용 후보와 시세를 사용해 실제 수량 변경이 있는 새 제안을 작성하세요.",
        "The read operation timed out",
        "Remote end closed connection without response",
        "timed out",
        "Ollama 응답이 제한 시간을 넘겼습니다.",
        "Ollama API에 연결할 수 없습니다: [WinError 10061] 대상 컴퓨터에서 연결을 거부했습니다",
        "KIS API에 연결할 수 없습니다: timed out",
        "새 주문 계획에 사용할 목표 포트폴리오가 없습니다. "
        "데이터 부족을 기록하되 허용 후보로 완전한 제안을 작성해 주세요.",
        "리스크 제약 위반 여부는 애플리케이션이 계산합니다. "
        "정책 준수 단정을 제거하고 투자 위험만 설명하세요.",
        "공식 데이터 API에 연결할 수 없습니다: [WinError 10013] 소켓 액세스를 시도했습니다",
        "SGOV의 원화 환산 주당 가격이 없습니다.",
        "Recovered stale planning operation.",
        "KIS API HTTP 500: 초당 거래건수를 초과하였습니다.",
        "KIS API HTTP 500: Gateway 라우팅 오류가 발생했습니다.",
        "AI 제안이 5회의 리스크 검사를 통과하지 못해 주문 계획을 준비하지 못했습니다. "
        "마지막 위반: 005930 목표 비중 2596.76%가 한도를 초과합니다. · "
        "AAPL 목표 비중 2446.19%가 한도를 초과합니다. · "
        "목표 수량의 평가금액이 계좌 총자산을 초과합니다.",
    ]

    def test_no_error_the_user_has_actually_seen_reaches_them_raw(self):
        unchanged = [
            raw for raw in self.ERRORS_SEEN_BY_USERS if self._friendly_error(raw) == raw
        ]

        self.assertEqual([], unchanged)

    def test_no_shown_error_keeps_english_library_text(self):
        for raw in self.ERRORS_SEEN_BY_USERS:
            shown = self._friendly_error(raw)
            for fragment in ("timed out", "WinError", "Remote end", "Recovered"):
                self.assertNotIn(fragment, shown, raw)

    def test_a_wall_of_risk_violations_is_replaced_by_one_sentence(self):
        # The risk engine concatenates every violation of the last attempt, which
        # filled the whole summary line with percentages nobody could act on.
        raw = self.ERRORS_SEEN_BY_USERS[-1]

        shown = self._friendly_error(raw)

        self.assertNotIn("2596.76", shown)
        self.assertLess(len(shown), len(raw))
        self.assertIn("안전 조건", shown)

    def test_messages_written_for_the_user_are_left_alone(self):
        # Rewriting these would lose the one thing the reader needs to do.
        for raw in (
            "Ollama가 설치되어 있지 않아요. Ollama를 설치한 뒤 다시 시도해 주세요.",
            "최신 AI 분석만 승인할 수 있습니다.",
            "제안 생성 이후 보유 종목이 변경되었습니다. 새 분석이 필요합니다.",
            "AI 요청사항은 600자 이내의 문장으로 입력해 주세요.",
            "필수 환경변수가 없습니다: KIS_APP_KEY",
        ):
            self.assertEqual(raw, self._friendly_error(raw))

    def _understanding_text(self, understanding):
        """Render the readback with the real functions, in node."""
        node = shutil.which("node")
        if node is None:
            self.skipTest("node를 찾을 수 없어 요청 표시를 실행하지 못했습니다.")
        pieces = [
            re.search(r"^const REQUEST_CONSTRAINT_LABELS = .*?^\};", self.script, re.S | re.M),
            re.search(r"^const REQUEST_TARGET_LABELS = .*?^\};", self.script, re.S | re.M),
            re.search(r"^function requestConstraintText\(.*?^\}", self.script, re.S | re.M),
            re.search(r"^function renderRequestUnderstanding\(.*?^\}", self.script, re.S | re.M),
            re.search(r"^function percentFromRatio\(.*?^\}", self.script, re.S | re.M),
            re.search(r"^const UNTARGETED_REQUEST_KINDS = .*?\]\);", self.script, re.S | re.M),
            re.search(r"^const CURRENCY_CODE = .*$", self.script, re.M),
        ]
        program = "\n".join(
            [
                'const number = new Intl.NumberFormat("ko-KR");',
                'const elements = { requestUnderstanding: { hidden: false, textContent: "" } };',
                *[piece.group(0) for piece in pieces],
                f"renderRequestUnderstanding({json.dumps(understanding)});",
                "console.log(JSON.stringify(elements.requestUnderstanding));",
            ]
        )
        result = subprocess.run(
            [node, "-e", program],
            capture_output=True, text=True, encoding="utf-8", check=True,
        )
        return json.loads(result.stdout)

    def test_the_reader_can_see_what_the_ai_read_out_of_their_request(self):
        # The application enforces this reading, so it has to be checkable.
        shown = self._understanding_text({
            "summary": "S&P 500 50%, 개별주 종목당 10% 이하",
            "constraints": [
                {"kind": "bucket_weight", "target": "s_and_p_500", "value": 0.5},
                {"kind": "max_per_stock_weight", "target": "", "value": 0.1},
            ],
        })

        self.assertFalse(shown["hidden"])
        self.assertIn("S&P 500 50%", shown["textContent"])
        self.assertIn("개별주 종목당 상한 10%", shown["textContent"])
        # Raw schema vocabulary must not reach the screen.
        self.assertNotIn("max_per_stock_weight", shown["textContent"])
        self.assertNotIn("s_and_p_500", shown["textContent"])

    def test_a_direction_is_shown_as_a_direction(self):
        shown = self._understanding_text({
            "summary": "현금 30% 이상, 원화 예수금 30% 이하",
            "constraints": [
                {"kind": "min_cash_weight", "target": "", "value": 0.3},
                {"kind": "max_cash_weight", "target": "KRW", "value": 0.3},
            ],
        })

        self.assertIn("현금 비중 하한 30%", shown["textContent"])
        self.assertIn("현금 비중 상한 · KRW 30%", shown["textContent"])

    def test_a_value_the_model_copied_into_target_is_not_shown_twice(self):
        # qwen3:8b returned {"kind": "cash_weight", "target": "0.3", "value": 0.3},
        # which rendered as "현금 비중 · 0.3 30%".
        shown = self._understanding_text({
            "summary": "현금 30%",
            "constraints": [
                {"kind": "cash_weight", "target": "0.3", "value": 0.3},
                {"kind": "max_per_stock_weight", "target": "0.05", "value": 0.05},
            ],
        })

        self.assertIn("현금 비중 30%", shown["textContent"])
        self.assertIn("개별주 종목당 상한 5%", shown["textContent"])
        self.assertNotIn("0.3", shown["textContent"])
        self.assertNotIn("0.05", shown["textContent"])

    def test_a_share_count_is_shown_as_shares_not_a_percentage(self):
        shown = self._understanding_text({
            "summary": "삼성전자 5주",
            "constraints": [
                {"kind": "symbol_quantity", "target": "005930", "value": 5}
            ],
        })

        self.assertIn("5주", shown["textContent"])
        self.assertNotIn("500%", shown["textContent"])

    def test_nothing_is_shown_when_the_user_asked_for_nothing(self):
        shown = self._understanding_text({"summary": "", "constraints": []})

        self.assertTrue(shown["hidden"])
        self.assertEqual("", shown["textContent"])

    def test_the_readback_sits_under_the_request_box_it_answers(self):
        request_box = self.html.index('id="ai-plan-request"')
        readback = self.html.index('id="request-understanding"')
        approval = self.html.index('class="proposal-approval"')

        self.assertLess(request_box, readback)
        self.assertLess(readback, approval)

    def _evaluate(self, expression, helpers=("compactWon", "niceAxis")):
        """Run one of app.js's pure chart helpers for real, in node.

        These are arithmetic, not markup, so asserting on their source text would
        prove nothing about the axis a user ends up looking at.
        """
        node = shutil.which("node")
        if node is None:
            self.skipTest("node를 찾을 수 없어 차트 계산을 실행하지 못했습니다.")
        sources = [
            re.search(rf"^function {name}\(.*?^}}", self.script, re.S | re.M).group(0)
            for name in helpers
        ]
        program = ";".join(
            [
                'const wonFormat = new Intl.NumberFormat("ko-KR",'
                " { maximumFractionDigits: 0 })",
                *sources,
                f"console.log(JSON.stringify({expression}))",
            ]
        )
        result = subprocess.run(
            [node, "-e", program],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        return json.loads(result.stdout)

    def test_trend_axis_rounds_outward_to_readable_ticks(self):
        axis = self._evaluate("niceAxis(9970460, 12479080)")
        self.assertLessEqual(axis["lower"], 9970460)
        self.assertGreaterEqual(axis["upper"], 12479080)
        self.assertGreaterEqual(len(axis["ticks"]), 3)
        self.assertEqual(axis["ticks"][0], axis["lower"])
        self.assertEqual(axis["ticks"][-1], axis["upper"])
        steps = {
            round(later - earlier, 6)
            for earlier, later in zip(axis["ticks"], axis["ticks"][1:])
        }
        self.assertEqual(1, len(steps), "축 눈금 간격이 일정해야 합니다.")

    def test_trend_axis_gives_a_flat_series_room_to_be_drawn(self):
        axis = self._evaluate("niceAxis(1000000, 1000000)")
        self.assertLess(axis["lower"], 1000000)
        self.assertGreater(axis["upper"], 1000000)

    def test_axis_ticks_are_short_enough_to_sit_beside_the_plot(self):
        labels = self._evaluate(
            "[12479080, 357046287, 9970460, 0, -2500000].map(compactWon)"
        )
        self.assertEqual(
            ["1248만", "3.6억", "997만", "0", "-250만"],
            labels,
        )
        for label in labels:
            self.assertLessEqual(len(label), 6)

    def test_each_trend_point_carries_its_change_against_the_previous_one(self):
        series = self._evaluate(
            """trendSeries([
              { captured_at: "2026-08-21T00:00:00Z", total_evaluation_amount: "12500000" },
              { captured_at: "2026-08-20T00:00:00Z", total_evaluation_amount: "10000000" },
              { captured_at: "2026-08-19T00:00:00Z", total_evaluation_amount: "10500000" }
            ]).map((point) => ({ value: point.value, change: point.change, rate: point.changeRate }))""",
            helpers=("trendSeries",),
        )
        # Oldest first, so the first point has nothing to compare against.
        self.assertEqual([10500000, 10000000, 12500000], [p["value"] for p in series])
        self.assertIsNone(series[0]["rate"])
        self.assertIsNone(series[0]["change"])
        self.assertAlmostEqual(-4.7619, series[1]["rate"], places=3)
        self.assertEqual(-500000, series[1]["change"])
        self.assertAlmostEqual(25.0, series[2]["rate"], places=6)
        self.assertEqual(2500000, series[2]["change"])

    def test_change_rate_is_signed_and_readable(self):
        self.assertEqual(
            ["+25.00%", "-4.76%", "+0.00%", "-12.5%"],
            self._evaluate(
                "[percent(25), percent(-4.7619), percent(0), percent(-12.456, 1)]",
                helpers=("percent",),
            ),
        )

    def test_return_chart_measures_cost_basis_not_total_assets(self):
        # The whole reason this chart exists: on a KIS paper account buying an
        # overseas stock inflates total assets, so the return chart must never
        # be derived from that number.
        series = re.search(
            r"^function returnSeries\(.*?^}", self.script, re.S | re.M
        ).group(0)
        self.assertIn("position_return_rate", series)
        self.assertIn("position_cost_amount", series)
        self.assertNotIn("total_evaluation_amount", series)
        bars = re.search(
            r"^function renderBarChart\(.*?^}", self.script, re.S | re.M
        ).group(0)
        # A sample with no value keeps its slot but gets no bar, never a zero.
        self.assertIn("if (!Number.isFinite(amount)) continue;", bars)
        self.assertIn("niceAxis(Math.min(0, ...values), Math.max(0, ...values))", bars)

    def test_the_level_and_the_move_are_two_separate_charts(self):
        level = re.search(
            r"^function renderReturnChart\(.*?^}", self.script, re.S | re.M
        ).group(0)
        move = re.search(
            r"^function renderReturnChangeChart\(.*?^}", self.script, re.S | re.M
        ).group(0)
        # A steady -10% and a -10% that just fell five points are identical on
        # the level chart, so the move has to be drawn on its own.
        self.assertIn("sample.rate", level)
        self.assertNotIn("sample.delta", level)
        self.assertIn("sample.delta", move)
        self.assertIn("elements.changeChart", move)
        self.assertIn("elements.returnChart", level)
        for element_id in ("change-chart", "change-summary"):
            self.assertIn(f'id="{element_id}"', self.html)

    def test_a_gap_in_cost_basis_does_not_swallow_the_comparison(self):
        series = self._evaluate(
            """returnSeries([
              { captured_at: "2026-08-21T00:00:00Z", position_return_rate: 0.0027 },
              { captured_at: "2026-08-20T00:00:00Z", position_return_rate: null },
              { captured_at: "2026-08-19T00:00:00Z", position_return_rate: -0.0478 }
            ]).map((s) => ({ rate: s.rate, delta: s.delta }))""",
            helpers=("returnSeries",),
        )
        self.assertIsNone(series[0]["delta"])
        self.assertIsNone(series[1]["rate"])
        self.assertIsNone(series[1]["delta"])
        # The last reading compares across the gap, to the one before it.
        self.assertAlmostEqual(5.05, series[2]["delta"], places=6)

    def test_an_unchanged_reading_is_drawn_as_neither_gain_nor_loss(self):
        body = re.search(
            r"^function renderBarChart\(.*?^}", self.script, re.S | re.M
        ).group(0)
        self.assertIn('amount === 0 ? "#b9c2bb"', body)

    def test_a_move_in_a_rate_is_labelled_in_percentage_points(self):
        # 0.27% after -0.48% moved 0.75 percentage points; calling that "+0.75%"
        # would name a different quantity.
        self.assertEqual(
            ["+0.75%p", "-2.46%p", "+0.00%p"],
            self._evaluate(
                "[percentPoint(0.27 - -0.478), percentPoint(-10.351 - -7.895), percentPoint(0)]",
                helpers=("percentPoint",),
            ),
        )

    def test_every_chart_reports_the_hovered_sample(self):
        # The line chart registers its own samples; the bar charts share
        # renderBarChart, which registers theirs.
        self.assertIn("registerChartHover(\n    elements.assetTrendChart,", self.script)
        bars = re.search(
            r"^function renderBarChart\(.*?^}", self.script, re.S | re.M
        ).group(0)
        self.assertIn("registerChartHover(", bars)
        for canvas in ("returnChart", "changeChart"):
            self.assertIn(f"renderBarChart(elements.{canvas}, {{", self.script)
        self.assertIn('canvas.addEventListener("pointermove"', self.script)
        self.assertIn('canvas.addEventListener("pointerleave", clearHighlight)', self.script)
        # A pinned tooltip is measured against the canvas's viewport box, so any
        # scroll or resize has to dismiss it.
        self.assertIn('window.addEventListener("scroll", hideChartTooltip', self.script)
        self.assertIn('<div id="chart-tooltip"', self.html)

    def test_allocation_legend_shares_the_card_instead_of_scrolling(self):
        body = re.search(r"\.allocation-body \{(.*?)\}", self.styles, re.S).group(1)
        self.assertIn("grid-template-columns", body)
        legend = re.search(r"\.chart-legend \{(.*?)\}", self.styles, re.S).group(1)
        self.assertNotIn("overflow-y", legend)
        self.assertNotIn("max-height", legend)

    def test_short_tabs_do_not_inherit_the_longest_tab_scroll_length(self):
        # Flex siblings share the tallest one's height, so a 5-item holdings tab
        # would otherwise scroll as far as a 200-row order history.
        track = re.search(r"\.tab-track \{(.*?)\}", self.styles, re.S).group(1)
        self.assertIn("align-items: flex-start", track)
        self.assertIn("overflow-y: hidden", track)
        self.assertIn("function syncTrackHeight()", self.script)
        for trigger in ("ResizeObserver(syncTrackHeight)", "syncTrackHeight();"):
            self.assertIn(trigger, self.script)

    def test_home_chart_cards_size_to_their_content(self):
        home = re.search(
            r'\.tab-panel\[data-panel="home"\] \{(.*?)\n  \}', self.styles, re.S
        ).group(1)
        self.assertIn("align-items: start", home)
        self.assertIn("grid-template-rows", home)

    def test_no_layout_offsets_survive_from_the_pre_tab_page(self):
        for dead in (
            ".analysis-section",
            ".risk-section",
            ".order-plan-section",
            ".research-section",
            ".automation-settings",
        ):
            self.assertNotIn(dead, self.styles)


if __name__ == "__main__":
    unittest.main()
