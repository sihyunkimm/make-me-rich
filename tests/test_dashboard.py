import os
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from unittest.mock import Mock, patch

from make_me_rich.dashboard import (
    FINGERPRINTED_ASSETS,
    WEB_ROOT,
    DashboardHandler,
    DashboardServer,
    asset_fingerprint,
    render_index_document,
)
from make_me_rich.config import KisSettings
from make_me_rich.kis import KisApiError
from make_me_rich.risk import RiskPolicy
from make_me_rich.storage import SnapshotStore


RISK_POLICY_TEXT = """version = 1

[portfolio]
max_position_weight = 0.10
max_country_weight = 0.70
max_currency_weight = 0.80
min_cash_weight = 0.05

[trading]
max_orders_per_trading_day = 10
max_daily_turnover = 0.20
allow_market_orders = false
require_fresh_quote = true
max_quote_age_minutes = 10

[automation]
default_mode = "shadow"
require_source_attribution = true
require_risk_approval = true
allow_ai_policy_changes = false
"""


class DashboardHandlerTests(unittest.TestCase):
    def test_risk_policy_payload_exposes_every_enforced_policy(self):
        with TemporaryDirectory() as temporary_directory:
            policy_path = Path(temporary_directory) / "risk.toml"
            policy_path.write_text(RISK_POLICY_TEXT, encoding="utf-8")
            handler = DashboardHandler.__new__(DashboardHandler)
            handler.server = Mock()
            handler.server.risk_policy = policy_path

            payload = handler._risk_policy_payload()

        self.assertEqual(0.10, payload["values"]["max_position_weight"])
        self.assertEqual(10, payload["values"]["max_orders_per_trading_day"])
        self.assertEqual(10, payload["values"]["max_quote_age_minutes"])
        self.assertNotIn("max_daily_loss", payload["values"])
        self.assertNotIn("max_drawdown", payload["values"])
        self.assertTrue(payload["values"]["require_fresh_quote"])
        self.assertTrue(payload["values"]["require_source_attribution"])
        self.assertIn(
            {"label": "주문 환경", "value": "KIS 모의투자만"},
            payload["fixed_constraints"],
        )
        constraints = {
            item["label"]: item["value"] for item in payload["fixed_constraints"]
        }
        markets = constraints["주문 가능 시장"]
        self.assertIn("KRX", markets)
        # Naming a market the universe loader now refuses at load time tells
        # the user to write a config that cannot start the app.
        for market in ("NASDAQ", "NYSE", "AMEX", "홍콩", "도쿄", "베트남"):
            self.assertNotIn(market, markets)
        self.assertIn("원화", constraints["결제 통화"])
        # Scheduled operation is gone and live accounts cannot submit at all, so
        # no safety note may still describe either as something the user gets.
        for value in constraints.values():
            self.assertNotIn("자동 운용", value)
            self.assertNotIn("실계좌", value)
        self.assertEqual("default", payload["investment_appetite"])

    def test_update_risk_policy_persists_ratio_changes(self):
        with TemporaryDirectory() as temporary_directory:
            policy_path = Path(temporary_directory) / "risk.toml"
            policy_path.write_text(RISK_POLICY_TEXT, encoding="utf-8")
            handler = DashboardHandler.__new__(DashboardHandler)
            handler.server = Mock()
            handler.server.risk_policy = policy_path

            payload = handler._update_risk_policy(
                {
                    "values": {
                        "max_position_weight": 0.12,
                        "max_orders_per_trading_day": 15,
                        "max_quote_age_minutes": 20,
                        "require_fresh_quote": False,
                        "require_source_attribution": False,
                    }
                }
            )

            policy = RiskPolicy.from_toml(policy_path)
            self.assertEqual(0.12, policy.max_position_weight)
            self.assertEqual(15, policy.max_orders_per_trading_day)
            self.assertEqual(20, policy.max_quote_age_minutes)
            self.assertFalse(policy.require_fresh_quote)
            self.assertFalse(policy.require_source_attribution)
            self.assertEqual(0.12, payload["values"]["max_position_weight"])
            written_policy = policy_path.read_text(encoding="utf-8")
            self.assertNotIn("[loss_limits]", written_policy)
            self.assertNotIn("max_daily_loss", written_policy)
            self.assertNotIn("max_drawdown", written_policy)
            self.assertNotIn("max_quote_age_seconds", written_policy)

    def test_update_risk_policy_applies_investment_appetite_preset(self):
        with TemporaryDirectory() as temporary_directory:
            policy_path = Path(temporary_directory) / "risk.toml"
            policy_path.write_text(RISK_POLICY_TEXT, encoding="utf-8")
            handler = DashboardHandler.__new__(DashboardHandler)
            handler.server = Mock()
            handler.server.risk_policy = policy_path

            payload = handler._update_risk_policy(
                {"investment_appetite": "aggressive", "values": {}}
            )

            policy = RiskPolicy.from_toml(policy_path)
            self.assertEqual(0.30, policy.max_position_weight)
            self.assertEqual(0.00, policy.min_cash_weight)
            self.assertEqual("aggressive", payload["investment_appetite"])

    def test_stale_account_state_uses_actionable_message(self):
        captured_at = (datetime.now(timezone.utc) - timedelta(minutes=31)).isoformat()
        snapshot = {"captured_at": captured_at}

        with self.assertRaisesRegex(ValueError, "최신 잔고.*새 주문 계획"):
            DashboardHandler._ensure_account_state_current(
                snapshot, snapshot, "주문 계획"
            )

    def test_stale_snapshot_requires_a_new_plan_after_sync(self):
        snapshot = {
            "captured_at": (
                datetime.now(timezone.utc) - timedelta(minutes=31)
            ).isoformat()
        }

        with self.assertRaisesRegex(ValueError, "다시 승인할 수 없으므로 새 주문 계획"):
            DashboardHandler._ensure_snapshot_recent(snapshot)

    def test_latest_fx_balance_reuses_plan_when_holdings_are_unchanged(self):
        captured_at = datetime.now(timezone.utc).isoformat()
        positions = [
            {
                "pdno": "AAPL",
                "market": "NASD",
                "currency": "USD",
                "hldg_qty": "1",
                "market_data": {"price": "100", "base_price": "140000"},
            }
        ]
        reference = {
            "id": 4,
            "captured_at": captured_at,
            "environment": "paper",
            "total_evaluation_amount": "1000000",
            "positions": positions,
            "overseas_currencies": [],
        }
        latest = {
            **reference,
            "id": 8,
            "total_evaluation_amount": "999000",
            "positions": [{**positions[0]}],
            "overseas_currencies": [{"currency": "USD", "amount": "100"}],
        }

        planning = DashboardHandler._planning_snapshot_for_latest_account(
            reference, latest
        )

        self.assertEqual(8, planning["id"])
        self.assertEqual(latest["overseas_currencies"], planning["overseas_currencies"])
        self.assertEqual(reference["positions"], planning["positions"])

    def test_latest_account_cannot_reuse_plan_after_holdings_change(self):
        captured_at = datetime.now(timezone.utc).isoformat()
        reference = {
            "id": 4,
            "captured_at": captured_at,
            "environment": "paper",
            "positions": [{"pdno": "AAPL", "hldg_qty": "1"}],
        }
        latest = {
            **reference,
            "id": 8,
            "positions": [{"pdno": "AAPL", "hldg_qty": "2"}],
        }

        with self.assertRaisesRegex(ValueError, "보유 종목.*새 분석"):
            DashboardHandler._planning_snapshot_for_latest_account(
                reference, latest
            )

    def test_reused_plan_refreshes_quotes_without_calling_ai(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.env_file = Path(".env")
        handler.server.store.latest_research_context.return_value = None
        snapshot = {
            "positions": [
                {
                    "pdno": "AAPL",
                    "market": "NASD",
                    "currency": "USD",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                }
            ],
            "overseas_currencies": [
                {"currency": "USD", "amount": "100", "exchange_rate": "1400"}
            ],
        }
        proposal = {
            "allocations": [{
                "symbol": "AAPL",
                "target_quantity": 1,
                "max_price_deviation_rate": 0.05,
            }]
        }

        with (
            patch(
                "make_me_rich.dashboard.KisSettings.from_env",
                return_value=KisSettings("paper", "key", "secret", "12345678"),
            ),
            patch("make_me_rich.dashboard.KisClient") as client,
        ):
            client.return_value.get_overseas_quote.return_value = {"last": "100"}
            handler._refresh_reused_proposal_market_data(snapshot, proposal)

        market_data = snapshot["positions"][0]["market_data"]
        self.assertEqual("100", market_data["price"])
        self.assertEqual("140000", market_data["base_price"])
        client.return_value.get_overseas_quote.assert_called_once_with(
            "NASD", "AAPL"
        )

    def test_order_plan_preview_does_not_create_approvals_or_orders(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.risk_policy = Path("config/risk-policy.example.toml")
        handler.server.store.trading_activity_metrics.return_value = {
            "submitted_order_count": 0,
            "submitted_turnover_notional": 0.0,
        }
        draft = {
            "status": "DRAFT",
            "analysis_id": 7,
            "snapshot_id": 4,
            "orders": [
                {
                    "base_price": "10000",
                    "quantity": 1,
                    "order_type": "LIMIT",
                }
            ],
            "blockers": [],
        }
        handler._build_order_draft_for_analysis = Mock(
            return_value=(
                draft,
                {"id": 4, "total_evaluation_amount": "1000000"},
                {
                    "evaluation_scope": "proposal",
                    "analysis_id": 7,
                    "allocations": [],
                    "cash_weight": 1.0,
                    "all_sources_attributed": True,
                },
                {"id": 9},
                {"status": "proposed"},
            )
        )

        preview = handler._preview_order_plan(7)

        self.assertTrue(preview["preview"])
        self.assertEqual("DRAFT", preview["status"])
        self.assertTrue(preview["risk"]["passed"])
        handler.server.store.approve_proposal.assert_not_called()
        handler.server.store.save_order_plan.assert_not_called()
        handler.server.store.approve_execution.assert_not_called()

    def test_order_plan_preview_route_uses_analysis_id(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.path = "/api/order-plans/preview"
        handler.headers = {"Content-Type": "application/json", "Content-Length": "18"}
        handler.rfile = Mock()
        handler.rfile.read.return_value = b'{"analysis_id": 7}'
        handler.server = Mock()
        handler._preview_order_plan = Mock(return_value={"preview": True})
        handler._send_json = Mock()

        handler.do_POST()

        handler._preview_order_plan.assert_called_once_with(7)
        handler._send_json.assert_called_once_with({"preview": True}, status=201)

    def test_combined_approval_route_uses_analysis_id(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.path = "/api/portfolio-changes/approve"
        handler.headers = {"Content-Type": "application/json", "Content-Length": "18"}
        handler.rfile = Mock()
        handler.rfile.read.return_value = b'{"analysis_id": 7}'
        handler.server = Mock()
        handler._approve_portfolio_change = Mock(return_value={"execution_approval": {"id": 6}})
        handler._send_json = Mock()

        handler.do_POST()

        handler._approve_portfolio_change.assert_called_once_with(7)
        handler._send_json.assert_called_once_with(
            {"execution_approval": {"id": 6}}, status=201
        )

    def test_combined_approval_creates_proposal_and_execution_approval(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.store.order_submission_control.return_value = {
            "orders_enabled": True,
            "unresolved_order_count": 0,
        }
        handler.server.store.approval_for_analysis.side_effect = [None, {"id": 2}]
        handler.server.store.order_plan_for_approval.return_value = {
            "id": 5,
            "status": "DRAFT",
        }
        handler.server.store.execution_approval_for_plan.return_value = None
        handler._approve_latest_proposal = Mock(return_value={"id": 2})
        handler._approve_order_execution = Mock(return_value={"id": 6})

        result = handler._approve_portfolio_change(7)

        self.assertEqual({"id": 2}, result["proposal_approval"])
        self.assertEqual({"id": 5, "status": "DRAFT"}, result["order_plan"])
        self.assertEqual({"id": 6}, result["execution_approval"])
        handler._approve_latest_proposal.assert_called_once_with(7)
        handler._approve_order_execution.assert_called_once_with(5)

    def test_combined_approval_stops_at_blocked_order_plan(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.store.order_submission_control.return_value = {
            "orders_enabled": True,
            "unresolved_order_count": 0,
        }
        handler.server.store.approval_for_analysis.return_value = {"id": 2}
        handler.server.store.order_plan_for_approval.return_value = {
            "id": 5,
            "status": "BLOCKED",
        }
        handler.server.store.execution_approval_for_plan.return_value = None

        result = handler._approve_portfolio_change(7)

        self.assertIsNone(result["execution_approval"])
        handler.server.store.approve_execution.assert_not_called()

    def test_combined_approval_replaces_only_unsubmitted_waiting_orders(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.store.order_submission_control.return_value = {
            "orders_enabled": True,
            "open_order_count": 2,
            "replaceable_pending_order_count": 2,
            "non_replaceable_open_order_count": 0,
        }
        handler.server.store.approval_for_analysis.return_value = {"id": 3}
        handler.server.store.order_plan_for_approval.return_value = {
            "id": 8,
            "status": "DRAFT",
        }
        handler.server.store.execution_approval_for_plan.return_value = None
        handler._approve_order_execution = Mock(return_value={"id": 9})

        result = handler._approve_portfolio_change(11)

        self.assertEqual(2, result["superseded_order_count"])
        handler._approve_order_execution.assert_called_once_with(8)

    def test_shadow_run_route_starts_background_analysis(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.path = "/api/operations/shadow-run"
        body = b'{"user_request":"keep cash"}'
        handler.headers = {
            "Content-Type": "application/json",
            "Content-Length": str(len(body)),
        }
        handler.rfile = Mock()
        handler.rfile.read.return_value = body
        handler.server = Mock()
        handler.server.start_shadow_run.return_value = True
        handler._send_json = Mock()

        handler.do_POST()

        handler.server.start_shadow_run.assert_called_once_with("keep cash")
        handler._send_json.assert_called_once_with(
            {"status": "accepted", "command": "shadow-run"}, status=202
        )

    def test_shadow_run_route_rejects_duplicate_execution(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.path = "/api/operations/shadow-run"
        handler.headers = {"Content-Type": "application/json", "Content-Length": "2"}
        handler.rfile = Mock()
        handler.rfile.read.return_value = b"{}"
        handler.server = Mock()
        handler.server.start_shadow_run.return_value = False
        handler._send_json = Mock()

        handler.do_POST()

        handler._send_json.assert_called_once_with(
            {"error": "이미 계획을 만들고 있습니다."}, status=409
        )

    def test_shadow_run_cancel_route_signals_active_generation(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.path = "/api/operations/shadow-run/cancel"
        handler.headers = {"Content-Type": "application/json", "Content-Length": "2"}
        handler.rfile = Mock()
        handler.rfile.read.return_value = b"{}"
        handler.server = Mock()
        handler.server.cancel_shadow_run.return_value = True
        handler._send_json = Mock()

        handler.do_POST()

        handler.server.cancel_shadow_run.assert_called_once_with()
        handler._send_json.assert_called_once_with(
            {"status": "accepted", "command": "shadow-run-cancel"}, status=202
        )

    def test_audit_route_uses_requested_limit(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.path = "/api/audit?limit=7"
        handler.server = Mock()
        handler.server.store.audit_history.return_value = [{"id": 1}]
        handler._send_json = Mock()

        handler.do_GET()

        handler.server.store.audit_history.assert_called_once_with(7)
        handler._send_json.assert_called_once_with([{"id": 1}])

    def test_health_route_returns_store_status(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.path = "/api/health"
        handler.server = Mock()
        handler.server.store.health.return_value = {"status": "ready"}
        handler._send_json = Mock()

        handler.do_GET()

        handler.server.store.health.assert_called_once_with()
        handler._send_json.assert_called_once_with({"status": "ready"})

    def test_latest_risk_route_returns_store_result(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.path = "/api/risk/latest"
        handler.server = Mock()
        handler.server.store.latest_risk_evaluation.return_value = {"passed": True}
        handler._send_json = Mock()

        handler.do_GET()

        handler.server.store.latest_risk_evaluation.assert_called_once_with()
        handler._send_json.assert_called_once_with({"passed": True})

    def test_latest_approval_route_returns_store_result(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.path = "/api/approvals/latest"
        handler.server = Mock()
        handler.server.store.latest_approval.return_value = {"id": 3}
        handler._send_json = Mock()

        handler.do_GET()

        handler.server.store.latest_approval.assert_called_once_with()
        handler._send_json.assert_called_once_with({"id": 3})

    def test_portfolio_plan_route_returns_selectable_history(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.path = "/api/portfolio-plans?limit=7"
        handler.server = Mock()
        handler._portfolio_plan_options_payload = Mock(
            return_value=[{"analysis": {"id": 8}}]
        )
        handler._send_json = Mock()

        handler.do_GET()

        handler._portfolio_plan_options_payload.assert_called_once_with(7)
        handler._send_json.assert_called_once_with([{"analysis": {"id": 8}}])

    def test_portfolio_plan_options_keep_approved_and_new_analysis(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        fresh = datetime.now(timezone.utc).isoformat()
        stale = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        handler.server.store.analysis_history.return_value = [
            {
                "id": 8,
                "snapshot_id": 18,
                "result": {"proposal": {"status": "proposed"}},
            },
            {
                "id": 7,
                "snapshot_id": 17,
                "result": {"proposal": {"status": "proposed"}},
            },
        ]
        handler.server.store.latest_risk_evaluation.return_value = {
            "id": 12,
            "plan": {"analysis_id": 8},
        }
        handler.server.store.completed_plan_analysis_ids.return_value = {8}
        handler.server.store.approval_for_analysis.side_effect = [
            None,
            {"id": 3, "risk_evaluation_id": 10},
        ]
        handler.server.store.order_plan_for_approval.return_value = {"id": 5}
        handler.server.store.execution_approval_for_plan.return_value = {"id": 6}
        handler.server.store.get_risk_evaluation.return_value = {"id": 10}
        handler.server.store.active_order_plan_ids.return_value = {5}
        handler.server.store.get_snapshot.side_effect = [
            {"captured_at": fresh},
            {"captured_at": stale},
        ]

        options = handler._portfolio_plan_options_payload()

        self.assertEqual([8, 7], [item["analysis"]["id"] for item in options])
        self.assertIsNone(options[0]["proposal_approval"])
        self.assertEqual(12, options[0]["risk"]["id"])
        self.assertEqual(3, options[1]["proposal_approval"]["id"])
        self.assertEqual(5, options[1]["order_plan"]["id"])
        self.assertEqual(6, options[1]["execution_approval"]["id"])

    def test_an_expired_plan_is_listed_with_the_reason_it_cannot_be_approved(self):
        """It used to vanish, which is how a run could announce itself finished
        and leave the approval panel with nothing at all to show for it."""
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.store.analysis_history.return_value = [
            {
                "id": 8,
                "snapshot_id": 18,
                "result": {"proposal": {"status": "proposed"}},
            }
        ]
        handler.server.store.latest_risk_evaluation.return_value = {
            "id": 12,
            "plan": {"analysis_id": 8},
        }
        handler.server.store.completed_plan_analysis_ids.return_value = {8}
        handler.server.store.approval_for_analysis.return_value = None
        handler.server.store.active_order_plan_ids.return_value = set()
        handler.server.store.get_snapshot.return_value = {
            "captured_at": (
                datetime.now(timezone.utc) - timedelta(hours=1)
            ).isoformat()
        }

        options = handler._portfolio_plan_options_payload()

        self.assertEqual([8], [item["analysis"]["id"] for item in options])
        self.assertFalse(options[0]["approvable"])
        self.assertIn("계좌 기준 시간", options[0]["unapprovable_reason"])

    def test_portfolio_plan_options_hide_intermediate_revision(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        fresh = datetime.now(timezone.utc).isoformat()
        handler.server.store.analysis_history.return_value = [
            {
                "id": 178,
                "snapshot_id": 108,
                "result": {"proposal": {"status": "proposed"}},
            },
            {
                "id": 177,
                "snapshot_id": 108,
                "result": {"proposal": {"status": "proposed"}},
            },
        ]
        handler.server.store.latest_risk_evaluation.return_value = {
            "id": 56,
            "plan": {"analysis_id": 178},
        }
        handler.server.store.completed_plan_analysis_ids.return_value = {178}
        handler.server.store.active_order_plan_ids.return_value = set()
        handler.server.store.approval_for_analysis.return_value = None
        handler.server.store.get_snapshot.return_value = {"captured_at": fresh}

        options = handler._portfolio_plan_options_payload()

        self.assertEqual([178], [item["analysis"]["id"] for item in options])

    def test_a_settled_approval_stays_readable_after_its_orders_finish(self):
        """An approval the user gave used to disappear the moment its orders
        stopped moving, leaving no record of what they had approved."""
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.store.analysis_history.return_value = [
            {
                "id": 7,
                "snapshot_id": 17,
                "result": {"proposal": {"status": "proposed"}},
            }
        ]
        handler.server.store.latest_risk_evaluation.return_value = None
        handler.server.store.active_order_plan_ids.return_value = set()
        handler.server.store.approval_for_analysis.return_value = {
            "id": 3,
            "risk_evaluation_id": 10,
        }
        handler.server.store.order_plan_for_approval.return_value = {"id": 5}
        handler.server.store.execution_approval_for_plan.return_value = {"id": 6}
        handler.server.store.get_snapshot.return_value = {"positions": []}

        options = handler._portfolio_plan_options_payload()

        self.assertEqual([7], [item["analysis"]["id"] for item in options])
        self.assertEqual(6, options[0]["execution_approval"]["id"])
        self.assertFalse(options[0]["approvable"])
        self.assertIn("실행이 끝난", options[0]["unapprovable_reason"])

    def test_a_plan_whose_orders_are_still_moving_stays_approvable(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.store.analysis_history.return_value = [
            {
                "id": 7,
                "snapshot_id": 17,
                "result": {"proposal": {"status": "proposed"}},
            }
        ]
        handler.server.store.latest_risk_evaluation.return_value = None
        handler.server.store.active_order_plan_ids.return_value = {5}
        handler.server.store.approval_for_analysis.return_value = {
            "id": 3,
            "risk_evaluation_id": 10,
        }
        handler.server.store.order_plan_for_approval.return_value = {"id": 5}
        handler.server.store.execution_approval_for_plan.return_value = {"id": 6}
        handler.server.store.get_snapshot.return_value = {"positions": []}

        options = handler._portfolio_plan_options_payload()

        self.assertTrue(options[0]["approvable"])
        self.assertIsNone(options[0]["unapprovable_reason"])

    def _plan_options_across_snapshots(self, reference, latest, order_plan):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.store.analysis_history.return_value = [
            {
                "id": 8,
                "snapshot_id": 4,
                "result": {"proposal": {"status": "proposed"}},
            }
        ]
        handler.server.store.latest_risk_evaluation.return_value = None
        handler.server.store.completed_plan_analysis_ids.return_value = {8}
        handler.server.store.active_order_plan_ids.return_value = set()
        handler.server.store.approval_for_analysis.return_value = (
            {"id": 3, "risk_evaluation_id": 10} if order_plan else None
        )
        handler.server.store.order_plan_for_approval.return_value = order_plan
        handler.server.store.execution_approval_for_plan.return_value = None
        handler.server.store.get_risk_evaluation.return_value = {"id": 10}
        handler.server.store.get_snapshot.return_value = reference
        handler.server.store.latest.return_value = latest
        return handler._portfolio_plan_options_payload()[0]

    @staticmethod
    def _snapshot(snapshot_id, domestic):
        return {
            "id": snapshot_id,
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "environment": "paper",
            "domestic_evaluation_amount": domestic,
            "overseas_evaluation_amount": "0",
            "positions": [{"pdno": "005930", "market": "KRX",
                           "currency": "KRW", "hldg_qty": "1"}],
        }

    def test_a_newer_snapshot_does_not_by_itself_kill_an_unapproved_plan(self):
        """A 계좌 동기화 press makes a snapshot whose holdings are identical and
        whose valuation has drifted. The first approval rebuilds the draft
        against it, so refusing here would refuse an approval that works - and
        the page used to, on the plan's snapshot no longer being the newest."""
        option = self._plan_options_across_snapshots(
            self._snapshot(4, "10000000"), self._snapshot(5, "10008100"), None
        )

        self.assertTrue(option["approvable"])
        self.assertIsNone(option["unapprovable_reason"])

    def test_a_half_finished_approval_still_needs_the_valuation_it_was_sized_on(self):
        """Once an order plan is stored, approving it means taking those exact
        quantities - and they were sized from that snapshot's 평가금액."""
        option = self._plan_options_across_snapshots(
            self._snapshot(4, "10000000"),
            self._snapshot(5, "10008100"),
            {"id": 5, "status": "DRAFT"},
        )

        self.assertFalse(option["approvable"])
        self.assertIn("평가금액", option["unapprovable_reason"])

    def test_changed_holdings_stop_a_plan_whether_or_not_it_has_a_draft(self):
        sold = self._snapshot(5, "10000000")
        sold["positions"] = []

        for order_plan in (None, {"id": 5, "status": "DRAFT"}):
            option = self._plan_options_across_snapshots(
                self._snapshot(4, "10000000"), sold, order_plan
            )

            self.assertFalse(option["approvable"], order_plan)
            self.assertIn("보유 종목", option["unapprovable_reason"])

    def test_a_plan_carries_the_holdings_its_amounts_are_measured_from(self):
        """Costs are a distance from the account the plan was built against, so
        reading them off the newest snapshot priced the wrong holdings - which
        is why every plan but the very newest showed no money at all. Only the
        rows the arithmetic touches travel: whole snapshots for twenty plans
        are a third of a megabyte on every poll."""
        snapshot = {
            "positions": [
                {
                    "pdno": "005930",
                    "prdt_name": "삼성전자",
                    "hldg_qty": "1",
                    "market_data": {"price": "266000", "volume": "1234"},
                },
                {
                    "pdno": "069500",
                    "prdt_name": "KODEX 200",
                    "hldg_qty": "0",
                    "market_data": {"price": "108865"},
                },
                {
                    "pdno": "000660",
                    "prdt_name": "SK하이닉스",
                    "hldg_qty": "0",
                    "market_data": {"price": "1724000"},
                },
            ]
        }
        proposal = {"allocations": [{"symbol": "069500"}]}

        summary = DashboardHandler._plan_position_summary(snapshot, proposal)

        # The held row and the proposed row, not the untouched candidate.
        self.assertEqual(["005930", "069500"], [row["pdno"] for row in summary])
        self.assertEqual("KODEX 200", summary[1]["prdt_name"])
        self.assertEqual("108865", summary[1]["market_data"]["price"])
        self.assertNotIn("volume", summary[0]["market_data"])

    def test_latest_execution_approval_route_returns_store_result(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.path = "/api/execution-approvals/latest"
        handler.server = Mock()
        handler.server.store.latest_execution_approval.return_value = {"id": 6}
        handler._send_json = Mock()

        handler.do_GET()

        handler.server.store.latest_execution_approval.assert_called_once_with()
        handler._send_json.assert_called_once_with({"id": 6})

    def test_order_history_route_uses_requested_limit(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.path = "/api/orders?limit=7"
        handler.server = Mock()
        handler.server.store.order_history.return_value = [{"id": 1}]
        handler._send_json = Mock()

        handler.do_GET()

        handler.server.store.order_history.assert_called_once_with(7)
        handler._send_json.assert_called_once_with([{"id": 1}])

    def test_order_control_route_returns_current_state(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.path = "/api/order-control"
        handler.server = Mock()
        handler.server.store.order_submission_control.return_value = {
            "orders_enabled": False
        }
        handler._send_json = Mock()

        handler.do_GET()

        handler._send_json.assert_called_once_with({"orders_enabled": False})

    def test_cancel_orders_without_ids_cancels_everything_in_flight(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.env_file = Path(".env")
        expected = {"discarded_order_count": 2, "cancel_requested_order_count": 1}
        with (
            patch(
                "make_me_rich.dashboard.KisSettings.from_env",
                return_value=KisSettings("paper", "key", "secret", "12345678"),
            ),
            patch("make_me_rich.dashboard.KisClient") as client,
            patch(
                "make_me_rich.dashboard.cancel_active_orders",
                return_value=expected,
            ) as cancel,
        ):
            result = handler._cancel_orders(None)

        self.assertEqual(expected, result)
        cancel.assert_called_once_with(
            handler.server.store, client.return_value, "paper", None
        )

    def test_cancel_orders_passes_selected_ids(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.env_file = Path(".env")
        with (
            patch(
                "make_me_rich.dashboard.KisSettings.from_env",
                return_value=KisSettings("paper", "key", "secret", "12345678"),
            ),
            patch("make_me_rich.dashboard.KisClient") as client,
            patch(
                "make_me_rich.dashboard.cancel_active_orders", return_value={}
            ) as cancel,
        ):
            handler._cancel_orders([7, 9])

        cancel.assert_called_once_with(
            handler.server.store, client.return_value, "paper", [7, 9]
        )

    def test_cancel_orders_rejects_non_integer_ids(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.env_file = Path(".env")
        for payload in ([], "3", [True], ["3"], [1.5]):
            with self.subTest(payload=payload):
                with (
                    patch("make_me_rich.dashboard.cancel_active_orders") as cancel,
                    self.assertRaises(ValueError),
                ):
                    handler._cancel_orders(payload)
                cancel.assert_not_called()

    def test_submit_ready_orders_runs_submission_with_guards(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.env_file = Path(".env")
        expected = {"submitted_orders": [{"id": 1}]}
        with (
            patch(
                "make_me_rich.dashboard.KisSettings.from_env",
                return_value=KisSettings("paper", "key", "secret", "12345678"),
            ),
            patch("make_me_rich.dashboard.KisClient") as client,
            patch(
                "make_me_rich.dashboard.submit_ready_orders",
                return_value=expected,
            ) as submit,
        ):
            result = handler._submit_ready_orders()

        self.assertEqual(expected, result)
        # Non-strict: a closed market or paused switch must report a skip, not raise.
        submit.assert_called_once_with(
            handler.server.store, client.return_value, "paper"
        )

    def test_reconcile_orders_uses_configured_kis_environment(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.env_file = Path(".env")
        expected = {
            "quarantined_orders": [],
            "active_order_count": 0,
            "matched_order_count": 0,
            "updates": [],
        }
        with (
            patch(
                "make_me_rich.dashboard.KisSettings.from_env",
                return_value=KisSettings("paper", "key", "secret", "12345678"),
            ),
            patch("make_me_rich.dashboard.KisClient") as client,
            patch(
                "make_me_rich.dashboard.reconcile_paper_orders",
                return_value=expected,
            ) as reconcile,
        ):
            result = handler._reconcile_orders()

        self.assertEqual(expected, result)
        reconcile.assert_called_once_with(handler.server.store, client.return_value)

    def test_reconcile_orders_rejects_live_environment_without_kis_call(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.env_file = Path(".env")
        with (
            patch(
                "make_me_rich.dashboard.KisSettings.from_env",
                return_value=KisSettings("live", "key", "secret", "12345678"),
            ),
            patch("make_me_rich.dashboard.KisClient") as client,
            patch(
                "make_me_rich.dashboard.reconcile_paper_orders"
            ) as reconcile,
            self.assertRaisesRegex(KisApiError, "모의투자 환경"),
        ):
            handler._reconcile_orders()

        client.assert_not_called()
        reconcile.assert_not_called()

    def test_sync_account_saves_kis_snapshot(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.env_file = Path(".env")
        handler.server.store.save_balance.return_value = 8
        handler.server.store.latest.return_value = {"id": 8, "environment": "paper"}
        balance = {"positions": [], "summary": [], "overseas_summary": []}
        with (
            patch(
                "make_me_rich.dashboard.KisSettings.from_env",
                return_value=KisSettings("paper", "key", "secret", "12345678"),
            ),
            patch("make_me_rich.dashboard.KisClient") as client,
            patch(
                "make_me_rich.dashboard.collect_account_snapshot",
                return_value=balance,
            ) as collect,
        ):
            result = handler._sync_account()

        self.assertEqual(8, result["id"])
        collect.assert_called_once_with(client.return_value, "paper")
        handler.server.store.save_balance.assert_called_once_with(balance, "paper")

    def test_sync_account_values_positions_before_saving(self):
        # A sync that skips quotes and FX stores overseas holdings worth nothing,
        # which drops them from the account total and the allocation chart.
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.env_file = Path(".env")
        handler.server.store.save_balance.return_value = 9
        handler.server.store.latest.return_value = {"id": 9, "environment": "paper"}
        handler.server.store.latest_research_context.return_value = {
            "content": {"items": []}
        }
        positions = [
            {"pdno": "AAPL", "scope": "overseas", "currency": "USD", "hldg_qty": "1"}
        ]
        balance = {
            "positions": positions,
            "summary": [],
            "overseas_summary": [],
            "overseas_exchange_rates": [{"currency": "USD", "exchange_rate": "1400"}],
        }
        with (
            patch(
                "make_me_rich.dashboard.KisSettings.from_env",
                return_value=KisSettings("paper", "key", "secret", "12345678"),
            ),
            patch("make_me_rich.dashboard.KisClient") as client,
            patch(
                "make_me_rich.dashboard.collect_account_snapshot",
                return_value=balance,
            ),
            patch(
                "make_me_rich.account_sync.add_market_context",
                side_effect=lambda _client, rows: [
                    row.update({"market_data": {"price": "100"}}) for row in rows
                ],
            ),
        ):
            handler._sync_account()

        # Asserting the real conversion happened, not that a helper was called:
        # the call moved to account_sync once the monitor needed it too, and a
        # patch-target assertion would have passed while the monitor stayed broken.
        self.assertEqual("140000", positions[0]["krw_evaluation_amount"])

    def test_sync_account_still_saves_when_quotes_fail(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.env_file = Path(".env")
        handler.server.store.save_balance.return_value = 9
        handler.server.store.latest.return_value = {"id": 9, "environment": "paper"}
        handler.server.store.latest_research_context.return_value = None
        balance = {"positions": [], "summary": [], "overseas_summary": []}
        with (
            patch(
                "make_me_rich.dashboard.KisSettings.from_env",
                return_value=KisSettings("paper", "key", "secret", "12345678"),
            ),
            patch("make_me_rich.dashboard.KisClient"),
            patch(
                "make_me_rich.dashboard.collect_account_snapshot",
                return_value=balance,
            ),
            patch(
                "make_me_rich.dashboard.add_market_context",
                side_effect=KisApiError("시세 조회 실패"),
            ),
            patch("make_me_rich.dashboard.add_fx_valuation"),
        ):
            result = handler._sync_account()

        self.assertEqual(9, result["id"])
        handler.server.store.save_balance.assert_called_once_with(balance, "paper")

    def test_approval_requires_matching_latest_analysis_and_risk_check(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        captured_at = datetime.now(timezone.utc).isoformat()
        proposal = {"status": "proposed", "allocations": []}
        handler.server.store.latest_analysis.return_value = {
            "id": 7,
            "snapshot_id": 4,
            "result": {"proposal": proposal},
        }
        reference_snapshot = {
            "id": 4,
            "captured_at": captured_at,
            "environment": "paper",
            "total_evaluation_amount": "1000000",
            "domestic_evaluation_amount": "10000000",
            "overseas_evaluation_amount": "390764500",
            "positions": [
                {
                    "pdno": "005930",
                    "market": "KRX",
                    "currency": "KRW",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                }
            ],
        }
        handler.server.store.get_snapshot.return_value = reference_snapshot
        handler.server.store.latest.return_value = {
            **reference_snapshot,
            "id": 5,
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "positions": [],
        }
        handler.server.store.latest_risk_evaluation.return_value = {
            "id": 9,
            "passed": True,
            "plan": {
                "evaluation_scope": "proposal",
                "analysis_id": 7,
                "snapshot_id": 4,
            },
        }
        handler.server.store.approve_proposal.return_value = {"id": 2}
        handler.server.store.save_order_plan.return_value = {
            "id": 3,
            "approval_id": 2,
            "status": "DRAFT",
            "plan": {"orders": [], "blockers": []},
        }

        with (
            patch(
                "make_me_rich.dashboard.build_order_draft",
                return_value={"status": "DRAFT", "orders": [], "blockers": []},
            ) as build_draft,
            patch.object(
                handler, "_refresh_reused_proposal_market_data"
            ) as refresh_market_data,
            patch.object(handler, "_save_order_plan_risk") as save_risk,
        ):
            approval = handler._approve_latest_proposal(7)

        planning_snapshot = {
            **reference_snapshot,
            **handler.server.store.latest.return_value,
            "positions": reference_snapshot["positions"],
        }
        self.assertEqual({"id": 2}, approval)
        handler.server.store.approve_proposal.assert_called_once_with(
            7, 9, 5, proposal
        )
        build_draft.assert_called_once_with(
            planning_snapshot,
            {"analysis_id": 7, "proposal": proposal},
        )
        refresh_market_data.assert_called_once_with(planning_snapshot, proposal)
        handler.server.store.save_order_plan.assert_called_once_with(
            2,
            5,
            {
                "status": "DRAFT",
                "approval_id": 2,
                "orders": [],
                "blockers": [],
            },
        )
        # Pinning the whole plan dict made this test fail whenever the risk plan
        # gained a field; what it is really about is which snapshot and analysis
        # the saved evaluation belongs to.
        save_risk.assert_called_once()
        order_plan, risk_plan, snapshot = save_risk.call_args.args
        self.assertIs(handler.server.store.save_order_plan.return_value, order_plan)
        self.assertEqual(planning_snapshot, snapshot)
        self.assertEqual(7, risk_plan["analysis_id"])
        self.assertEqual(5, risk_plan["snapshot_id"])
        self.assertEqual([], risk_plan["allocations"])
        self.assertEqual(1.0, risk_plan["cash_weight"])

    def test_execution_approval_requires_matching_order_plan_risk(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.store.latest_order_plan.return_value = {
            "id": 5,
            "approval_id": 3,
            "snapshot_id": 4,
            "status": "DRAFT",
            "plan": {"orders": [{
                "symbol": "005930",
                "market": "KRX",
                "currency": "KRW",
                "side": "BUY",
                "quantity": 1,
                "current_quantity": 0,
                "target_quantity": 1,
                "limit_price": "100000",
                "reference_price": "100000",
                "minimum_price": "95000.00",
                "maximum_price": "105000.00",
                "max_price_deviation_rate": 0.05,
            }]},
        }
        reference_snapshot = {
            "id": 4,
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "environment": "paper",
            "domestic_evaluation_amount": "10000000",
            "overseas_evaluation_amount": "390764500",
            "positions": [
                {
                    "pdno": "005930",
                    "market": "KRX",
                    "currency": "KRW",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                }
            ],
        }
        handler.server.store.get_snapshot.return_value = reference_snapshot
        handler.server.store.latest.return_value = {
            **reference_snapshot,
            "id": 5,
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "positions": [],
        }
        handler.server.store.latest_risk_evaluation.return_value = {
            "id": 9,
            "passed": True,
            "plan": {"evaluation_scope": "order_plan", "order_plan_id": 5},
        }
        handler.server.store.order_submission_control.return_value = {
            "orders_enabled": True
        }
        handler.server.store.get_approval.return_value = {
            "proposal": {
                "allocations": [{
                    "symbol": "005930",
                    "target_quantity": 1,
                    "max_price_deviation_rate": 0.05,
                }]
            }
        }
        handler.server.store.approve_execution.return_value = {"id": 6}

        with patch(
            "make_me_rich.dashboard.build_order_draft",
            return_value={
                "status": "DRAFT",
                "orders": [{
                    "symbol": "005930",
                    "market": "KRX",
                    "currency": "KRW",
                    "side": "BUY",
                    "quantity": 1,
                    "current_quantity": 0,
                    "target_quantity": 1,
                }],
                "blockers": [],
            },
        ):
            approval = handler._approve_order_execution(5)

        self.assertEqual({"id": 6}, approval)
        handler.server.store.approve_execution.assert_called_once_with(
            5, 9, handler.server.store.latest_order_plan.return_value["plan"]["orders"]
        )

    def test_execution_approval_rejects_a_saved_unexecutable_target(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        captured_at = datetime.now(timezone.utc).isoformat()
        snapshot = {
            "id": 4,
            "captured_at": captured_at,
            "environment": "paper",
            "total_evaluation_amount": "9969960",
            "positions": [
                {
                    "pdno": "005930",
                    "hldg_qty": "1",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "255000"},
                }
            ],
        }
        handler.server.store.order_submission_control.return_value = {
            "orders_enabled": True
        }
        handler.server.store.latest_order_plan.return_value = {
            "id": 5,
            "approval_id": 5,
            "snapshot_id": 4,
            "status": "DRAFT",
            "plan": {"orders": [{"symbol": "005930", "side": "SELL"}]},
        }
        handler.server.store.get_snapshot.return_value = snapshot
        handler.server.store.latest.return_value = snapshot
        handler.server.store.get_approval.return_value = {
            "id": 5,
            "proposal": {
                "allocations": [
                    {"symbol": "005930", "target_weight": 0.01}
                ],
            },
        }

        with self.assertRaisesRegex(ValueError, "수량 주문.*005930"):
            handler._approve_order_execution(5)

        handler.server.store.approve_execution.assert_not_called()

    def test_execution_approval_rejects_orders_that_differ_from_target(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        captured_at = datetime.now(timezone.utc).isoformat()
        snapshot = {
            "id": 4,
            "captured_at": captured_at,
            "environment": "paper",
            "total_evaluation_amount": "1000000",
            "positions": [],
        }
        handler.server.store.order_submission_control.return_value = {
            "orders_enabled": True
        }
        handler.server.store.latest_order_plan.return_value = {
            "id": 5,
            "approval_id": 3,
            "snapshot_id": 4,
            "status": "DRAFT",
            "plan": {"orders": [{"symbol": "OLD"}]},
        }
        handler.server.store.get_snapshot.return_value = snapshot
        handler.server.store.latest.return_value = snapshot
        handler.server.store.get_approval.return_value = {"proposal": {}}

        with patch(
            "make_me_rich.dashboard.build_order_draft",
            return_value={
                "status": "DRAFT",
                "orders": [{"symbol": "NEW"}],
                "blockers": [],
            },
        ):
            with self.assertRaisesRegex(ValueError, "주문 준비안이 일치하지 않습니다"):
                handler._approve_order_execution(5)

        handler.server.store.approve_execution.assert_not_called()

    def test_saved_price_range_must_match_ai_proposal(self):
        approval = {
            "proposal": {
                "allocations": [{
                    "symbol": "AAPL",
                    "target_quantity": 1,
                    "max_price_deviation_rate": 0.05,
                }]
            }
        }
        order = {
            "symbol": "AAPL",
            "limit_price": "200",
            "reference_price": "200",
            "minimum_price": "190.00",
            "maximum_price": "210.00",
            "max_price_deviation_rate": 0.05,
        }

        self.assertTrue(
            DashboardHandler._stored_price_ranges_match_proposal(
                [order], approval
            )
        )
        self.assertFalse(
            DashboardHandler._stored_price_ranges_match_proposal(
                [{**order, "maximum_price": "220"}], approval
            )
        )

    def test_execution_approval_rejects_changed_account_state(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        captured_at = datetime.now(timezone.utc).isoformat()
        handler.server.store.latest_order_plan.return_value = {
            "id": 5,
            "snapshot_id": 4,
            "status": "DRAFT",
            "plan": {"orders": [{"symbol": "005930"}]},
        }
        handler.server.store.get_snapshot.return_value = {
            "id": 4,
            "captured_at": captured_at,
            "environment": "paper",
            "domestic_evaluation_amount": "10000000",
            "overseas_evaluation_amount": "390764500",
            "positions": [],
        }
        handler.server.store.latest.return_value = {
            "id": 5,
            "captured_at": captured_at,
            "environment": "paper",
            "domestic_evaluation_amount": "9000000",
            "overseas_evaluation_amount": "390764500",
            "positions": [],
        }
        handler.server.store.order_submission_control.return_value = {
            "orders_enabled": True
        }

        # The holdings are identical here; only the valuation moved, and the
        # message used to blame 구성 변경 for it.
        with self.assertRaisesRegex(ValueError, "계좌 평가금액이 달라졌습니다"):
            handler._approve_order_execution(5)

        handler.server.store.approve_execution.assert_not_called()

    def test_execution_approval_is_blocked_when_order_submission_is_paused(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.store.order_submission_control.return_value = {
            "orders_enabled": False
        }

        with self.assertRaisesRegex(ValueError, "중지"):
            handler._approve_order_execution(5)

        handler.server.store.latest_order_plan.assert_not_called()

    def test_execution_approval_is_blocked_by_unresolved_order(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.store.order_submission_control.return_value = {
            "orders_enabled": True,
            "unresolved_order_count": 1,
        }

        with self.assertRaisesRegex(ValueError, "미확정 주문"):
            handler._approve_order_execution(5)

        handler.server.store.latest_order_plan.assert_not_called()

    def test_order_plan_full_risk_is_saved_with_policy_hash(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.risk_policy = Path("config/risk-policy.example.toml")
        handler.server.store.trading_activity_metrics.return_value = {
            "submitted_order_count": 0,
            "submitted_turnover_notional": 0.0,
        }
        handler.server.store.save_risk_evaluation.return_value = 11
        proposal_plan = {
            "allocations": [
                {
                    "symbol": "005930",
                    "country": "KR",
                    "currency": "KRW",
                    "target_weight": 0.1,
                    "quote_age_minutes": 0.1,
                }
            ],
            "cash_weight": 0.9,
            "all_sources_attributed": True,
        }
        order_plan = {
            "id": 3,
            "approval_id": 2,
            "status": "DRAFT",
            "plan": {
                "orders": [
                    {
                        "base_price": "100000",
                        "quantity": 1,
                        "order_type": "LIMIT",
                    }
                ],
                "blockers": [],
            },
        }

        evaluation_id = handler._save_order_plan_risk(
            order_plan, proposal_plan, {"total_evaluation_amount": "1000000"}
        )

        self.assertEqual(11, evaluation_id)
        args = handler.server.store.save_risk_evaluation.call_args.args
        self.assertEqual(64, len(args[0]))
        self.assertEqual("order_plan", args[1]["evaluation_scope"])
        self.assertNotIn("daily_loss", args[1])
        self.assertNotIn("drawdown", args[1])
        self.assertEqual([], args[2])

    def test_approval_rejects_risk_check_for_another_analysis(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.server = Mock()
        handler.server.store.latest_analysis.return_value = {
            "id": 7,
            "snapshot_id": 4,
            "result": {"proposal": {"status": "proposed"}},
        }
        matching_snapshot = {
            "id": 4,
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "environment": "paper",
            "domestic_evaluation_amount": "10000000",
            "overseas_evaluation_amount": "390764500",
            "positions": [],
        }
        handler.server.store.get_snapshot.return_value = matching_snapshot
        handler.server.store.latest.return_value = matching_snapshot
        handler.server.store.latest_risk_evaluation.return_value = {
            "id": 9,
            "passed": True,
            "plan": {
                "evaluation_scope": "proposal",
                "analysis_id": 6,
                "snapshot_id": 4,
            },
        }

        with self.assertRaisesRegex(ValueError, "리스크 검사"):
            handler._approve_latest_proposal(7)

    def test_latest_research_route_returns_store_context(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.path = "/api/research/latest"
        handler.server = Mock()
        handler.server.store.latest_research_context.return_value = {"id": 1}
        handler._send_json = Mock()

        handler.do_GET()

        handler.server.store.latest_research_context.assert_called_once_with()
        handler._send_json.assert_called_once_with({"id": 1})

    def test_operation_history_route_uses_requested_limit(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.path = "/api/operations?limit=7"
        handler.server = Mock()
        handler.server.store.operation_history.return_value = [{"id": 1}]
        handler._send_json = Mock()

        handler.do_GET()

        handler.server.store.operation_history.assert_called_once_with(7)
        handler._send_json.assert_called_once_with([{"id": 1}])

    def test_latest_operation_route_returns_store_result(self):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.path = "/api/operations/latest"
        handler.server = Mock()
        handler.server.store.latest_operation.return_value = {"status": "completed"}
        handler._send_json = Mock()

        handler.do_GET()

        handler.server.store.latest_operation.assert_called_once_with()
        handler._send_json.assert_called_once_with({"status": "completed"})

class DashboardServerTests(unittest.TestCase):
    def test_stale_running_operation_is_recovered(self):
        server = DashboardServer.__new__(DashboardServer)
        server.store = Mock()
        server.store.operation_history.return_value = [
            {
                "id": 12,
                "status": "running",
                "started_at": (
                    datetime.now(timezone.utc) - timedelta(minutes=31)
                ).isoformat(),
            },
            {
                "id": 13,
                "status": "running",
                "started_at": datetime.now(timezone.utc).isoformat(),
            },
        ]

        server._recover_stale_operations()

        server.store.fail_operation.assert_called_once_with(
            12,
            "이전 계획 생성이 중단되어 새 계획을 만들 수 있도록 정리했습니다.",
        )

    def test_start_shadow_run_prevents_overlapping_threads(self):
        started = Event()
        release = Event()
        runner = Mock(side_effect=lambda _request, _cancel: (started.set(), release.wait(1)))
        server = DashboardServer.__new__(DashboardServer)
        server.store = Mock()
        server.store.latest_operation.return_value = None
        server.shadow_runner = runner
        server._shadow_lock = Lock()
        server._shadow_active = False
        server._shadow_cancel_event = None

        self.assertTrue(server.start_shadow_run())
        self.assertTrue(started.wait(1))
        self.assertFalse(server.start_shadow_run())
        release.set()

    def test_start_shadow_run_allows_planning_while_monitor_is_running(self):
        server = DashboardServer.__new__(DashboardServer)
        server.store = Mock()
        server.store.latest_operation.return_value = {"status": "running"}
        server.shadow_runner = Mock()
        server._shadow_lock = Lock()
        server._shadow_active = False
        server._shadow_cancel_event = None

        self.assertTrue(server.start_shadow_run())

    def test_shadow_runner_failure_releases_server_lock(self):
        server = DashboardServer.__new__(DashboardServer)
        server.shadow_runner = Mock(side_effect=RuntimeError("실패"))
        server._shadow_lock = Lock()
        server._shadow_active = True
        server._shadow_cancel_event = None

        server._run_shadow()

        self.assertFalse(server._shadow_active)

    def test_cancel_shadow_run_sets_the_current_cancel_event(self):
        server = DashboardServer.__new__(DashboardServer)
        server._shadow_lock = Lock()
        server._shadow_active = True
        server._shadow_cancel_event = Event()

        self.assertTrue(server.cancel_shadow_run())
        self.assertTrue(server._shadow_cancel_event.is_set())


class OrphanedPlanRunTests(unittest.TestCase):
    """A plan run whose process died leaves a row nothing can ever finish.

    `latest_operation` pins a running shadow-run ahead of every other row, so
    the page keeps showing that stage until something closes it. The only
    control it offers there is the cancel button, so that button has to work
    even though no thread is left to interrupt.
    """

    def _orphaned_server(self, store):
        server = DashboardServer.__new__(DashboardServer)
        server.store = store
        server._shadow_lock = Lock()
        server._shadow_active = False
        server._shadow_cancel_event = None
        return server

    def test_cancel_closes_a_run_no_thread_is_working_on(self):
        with TemporaryDirectory() as directory:
            store = SnapshotStore(Path(directory) / "orphan.db")
            store.update_operation(
                store.start_operation("shadow-run"), "enriching_market_data"
            )
            server = self._orphaned_server(store)

            self.assertTrue(server.cancel_shadow_run())

            self.assertEqual("canceled", store.latest_operation()["status"])

    def test_cancel_reports_nothing_to_cancel_when_no_run_is_open(self):
        with TemporaryDirectory() as directory:
            store = SnapshotStore(Path(directory) / "orphan.db")
            store.complete_operation(store.start_operation("shadow-run"))
            server = self._orphaned_server(store)

            self.assertFalse(server.cancel_shadow_run())

    def test_a_live_run_keeps_its_row_until_its_own_thread_writes_it(self):
        # Closing the row from here would tell the page the run ended while the
        # thread carried on spending KIS calls on it.
        with TemporaryDirectory() as directory:
            store = SnapshotStore(Path(directory) / "live.db")
            store.update_operation(
                store.start_operation("shadow-run"), "enriching_market_data"
            )
            server = self._orphaned_server(store)
            server._shadow_active = True
            server._shadow_cancel_event = Event()

            self.assertTrue(server.cancel_shadow_run())

            self.assertEqual("running", store.latest_operation()["status"])


class AssetCachingTests(unittest.TestCase):
    """The page must never serve a stale asset, and never need a manual bump."""

    def test_index_pins_every_asset_to_its_content_hash(self):
        html = render_index_document().decode("utf-8")
        for request_path, (filename, _) in FINGERPRINTED_ASSETS.items():
            with self.subTest(asset=request_path):
                self.assertIn(
                    f'"{request_path}?v={asset_fingerprint(filename)}"', html
                )

    def test_source_html_carries_no_hand_maintained_version(self):
        # A hand-bumped counter is silently wrong the first time it is forgotten.
        source = (WEB_ROOT / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("?v=", source)

    def test_fingerprint_follows_the_file_contents(self):
        path = WEB_ROOT / "app.js"
        original = path.read_bytes()
        before = asset_fingerprint("app.js")
        try:
            path.write_bytes(original + b"\n// probe\n")
            os.utime(path, ns=(time.time_ns(), time.time_ns() + 1_000_000))
            self.assertNotEqual(before, asset_fingerprint("app.js"))
        finally:
            path.write_bytes(original)
            os.utime(path, ns=(time.time_ns(), time.time_ns() + 2_000_000))
        self.assertEqual(before, asset_fingerprint("app.js"))

    def test_only_a_fingerprinted_url_may_be_cached(self):
        sent = {}

        def capture(data, content_type, *, status=200, cache_control="no-store"):
            sent["cache_control"] = cache_control

        handler = DashboardHandler.__new__(DashboardHandler)
        handler._send_bytes = capture
        handler.send_error = Mock()

        handler.path = "/app.js?v=deadbeef"
        DashboardHandler.do_GET(handler)
        self.assertEqual("public, max-age=31536000, immutable", sent["cache_control"])

        handler.path = "/app.js"
        DashboardHandler.do_GET(handler)
        self.assertEqual("no-cache", sent["cache_control"])

    def test_index_is_always_revalidated(self):
        sent = {}

        def capture(data, content_type, *, status=200, cache_control="no-store"):
            sent["cache_control"] = cache_control

        handler = DashboardHandler.__new__(DashboardHandler)
        handler._send_bytes = capture
        handler.path = "/"
        DashboardHandler.do_GET(handler)

        self.assertEqual("no-cache", sent["cache_control"])


if __name__ == "__main__":
    unittest.main()
