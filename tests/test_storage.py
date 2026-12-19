import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from make_me_rich.storage import SnapshotStore


class PositionCostBasisTests(unittest.TestCase):
    def test_uses_domestic_purchase_amount_and_converts_overseas(self):
        positions = [
            {
                "scope": "domestic",
                "hldg_qty": "1",
                "pchs_amt": "285000",
                "pchs_avg_pric": "285000",
            },
            {
                "scope": "overseas",
                "hldg_qty": "2",
                "pchs_avg_pric": "300",
                "market_data": {"fx_rate": "1400", "fx_quote_unit": 1},
            },
        ]

        # 285,000 + (300 x 2 x 1400)
        self.assertEqual(
            Decimal("1125000"),
            Decimal(SnapshotStore._position_cost_basis(positions)),
        )

    def test_ignores_positions_that_are_not_held(self):
        positions = [
            {"scope": "domestic", "hldg_qty": "0", "pchs_amt": "999999"},
        ]

        self.assertEqual("0", SnapshotStore._position_cost_basis(positions))

    def test_returns_none_when_overseas_rate_is_missing(self):
        # Showing a cost basis that silently omits a holding would be worse than
        # showing nothing, so the whole figure is withheld.
        positions = [
            {"scope": "overseas", "hldg_qty": "1", "pchs_avg_pric": "300"},
        ]

        self.assertIsNone(SnapshotStore._position_cost_basis(positions))

    def test_returns_none_when_purchase_price_is_unknown(self):
        positions = [{"scope": "domestic", "hldg_qty": "1"}]

        self.assertIsNone(SnapshotStore._position_cost_basis(positions))

    def test_held_domestic_amount_excludes_overseas_and_empty_positions(self):
        positions = [
            {"scope": "domestic", "hldg_qty": "1", "evlu_amt": "255500"},
            {"scope": "domestic", "hldg_qty": "0", "evlu_amt": "999999"},
            {"scope": "overseas", "hldg_qty": "1", "evlu_amt": "301"},
        ]

        self.assertEqual("255500", SnapshotStore._held_domestic_amount(positions))


class SnapshotStoreTests(unittest.TestCase):
    def test_empty_positions_are_reported_as_full_cash_allocation(self):
        self.store.save_balance(
            {
                "positions": [],
                "summary": [{"tot_evlu_amt": "10000000"}],
                "overseas_summary": [
                    {"frcr_evlu_tota": "390764500", "tot_asst_amt": "390764500"}
                ],
                "overseas_cash": [
                    {
                        "currency": "USD",
                        "amount": "0",
                        "krw_amount": "0",
                        "exchange_rate": "1500",
                    }
                ],
            },
            "paper",
        )

        snapshot = self.store.latest()

        self.assertEqual(0, snapshot["position_count"])
        self.assertEqual("10000000", snapshot["total_evaluation_amount"])
        self.assertEqual("0", snapshot["overseas_evaluation_amount"])
        self.assertEqual("390764500", snapshot["overseas_reported_total_amount"])
        self.assertEqual(
            "paper_virtual_buying_power_summary",
            snapshot["overseas_data_status"],
        )
        self.assertFalse(snapshot["overseas_reported_total_included"])
        self.assertEqual("10000000", snapshot["cash_evaluation_amount"])
        self.assertEqual(1.0, snapshot["cash_weight"])

    def test_legacy_overseas_total_is_excluded_without_detailed_balance(self):
        database = Path(self.temporary_directory.name) / "legacy.db"
        connection = sqlite3.connect(database)
        try:
            connection.execute(
                """
                CREATE TABLE account_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    captured_at TEXT NOT NULL,
                    environment TEXT NOT NULL,
                    total_evaluation_amount TEXT NOT NULL,
                    evaluation_profit_loss TEXT NOT NULL,
                    positions_json TEXT NOT NULL,
                    overseas_evaluation_amount TEXT NOT NULL DEFAULT '0',
                    overseas_profit_loss TEXT NOT NULL DEFAULT '0'
                )
                """
            )
            connection.execute(
                """
                INSERT INTO account_snapshots (
                    captured_at, environment, total_evaluation_amount,
                    evaluation_profit_loss, positions_json,
                    overseas_evaluation_amount, overseas_profit_loss
                ) VALUES (?, 'paper', '10000000', '0', '[]', '390764500', '0')
                """,
                (datetime.now(timezone.utc).isoformat(),),
            )
            connection.commit()
        finally:
            connection.close()

        snapshot = SnapshotStore(database).latest()

        self.assertEqual("10000000", snapshot["total_evaluation_amount"])
        self.assertEqual("0", snapshot["overseas_evaluation_amount"])
        self.assertEqual("390764500", snapshot["overseas_reported_total_amount"])
        self.assertEqual("legacy_unverified", snapshot["overseas_data_status"])

    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.store = SnapshotStore(Path(self.temporary_directory.name) / "snapshots.db")

    def _create_risk_approved_order(self, idempotency_key: str = "b" * 64) -> int:
        snapshot_id = self.store.save_balance({"positions": [], "summary": []}, "paper")
        analysis_id = self.store.save_analysis(
            snapshot_id, "model", "response", {"decision": "review"}
        )
        risk_id = self.store.save_risk_evaluation("hash", {}, [])
        proposal = self.store.approve_proposal(
            analysis_id, risk_id, snapshot_id, {"allocations": []}
        )
        plan = self.store.save_order_plan(
            proposal["id"], snapshot_id, {"status": "DRAFT", "orders": [], "blockers": []}
        )
        orders = [
            {
                "idempotency_key": idempotency_key,
                "symbol": "005930",
                "market": "KRX",
                "currency": "KRW",
                "side": "BUY",
                "quantity": 1,
                "limit_price": "10000",
                "reference_price": "10000",
                "base_price": "10000",
                "minimum_price": "9500",
                "maximum_price": "10500",
                "max_price_deviation_rate": 0.05,
            }
        ]
        self.store.approve_execution(plan["id"], risk_id, orders)
        return self.store.order_history()[0]["id"]

    def test_save_and_load_latest_snapshot(self):
        balance = {
            "positions": [
                {"pdno": "005930", "prdt_name": "삼성전자", "hldg_qty": "2"},
                {"pdno": "000660", "prdt_name": "SK하이닉스", "hldg_qty": "0"},
            ],
            "summary": [{"tot_evlu_amt": "150000", "evlu_pfls_smtl_amt": "12000"}],
        }
        captured_at = datetime(2026, 6, 30, 3, 0, tzinfo=timezone.utc)

        snapshot_id = self.store.save_balance(balance, "paper", captured_at)
        snapshot = self.store.latest()

        self.assertEqual(1, snapshot_id)
        self.assertIsNotNone(snapshot)
        self.assertEqual("150000", snapshot["total_evaluation_amount"])
        self.assertEqual(1, snapshot["position_count"])
        self.assertIsNone(snapshot["cash_weight"])
        self.assertEqual("005930", snapshot["positions"][0]["pdno"])
        self.assertEqual(snapshot, self.store.get_snapshot(snapshot_id))
        self.assertIsNone(self.store.get_snapshot(snapshot_id + 1))

    def test_update_snapshot_positions_keeps_snapshot_identity(self):
        snapshot_id = self.store.save_balance(
            {
                "positions": [
                    {
                        "pdno": "005930",
                        "prdt_name": "삼성전자",
                        "hldg_qty": "1",
                        "market_data": {"price": "70000"},
                    }
                ],
                "summary": [{"tot_evlu_amt": "1000000"}],
            },
            "paper",
        )
        snapshot = self.store.latest()
        snapshot["positions"][0]["market_data"] = {
            "price": "71000",
            "captured_at": datetime.now(timezone.utc).isoformat(),
        }

        self.store.update_snapshot_positions(
            snapshot_id,
            snapshot["positions"],
            reason="proposal_market_data_refresh",
        )

        updated = self.store.get_snapshot(snapshot_id)
        self.assertEqual(snapshot_id, updated["id"])
        self.assertEqual("71000", updated["positions"][0]["market_data"]["price"])
        latest_event = self.store.audit_history(1)[0]
        self.assertEqual("account_snapshot.positions_updated", latest_event["event_type"])
        self.assertEqual("proposal_market_data_refresh", latest_event["payload"]["reason"])

    def test_cash_weight_uses_domestic_and_overseas_cash_with_positions(self):
        self.store.save_balance(
            {
                "positions": [
                    {"pdno": "005930", "scope": "domestic", "hldg_qty": "2"}
                ],
                "summary": [
                    {"tot_evlu_amt": "10000000", "dnca_tot_amt": "2500000"}
                ],
                "overseas_cash": [
                    {"currency": "USD", "amount": "100", "krw_amount": "150000"}
                ],
            },
            "paper",
        )

        snapshot = self.store.latest()

        self.assertEqual("2650000", snapshot["cash_evaluation_amount"])
        self.assertAlmostEqual(2650000 / 10150000, snapshot["cash_weight"])

    def test_cash_allocation_subtracts_held_position_values_from_total(self):
        self.store.save_balance(
            {
                "positions": [
                    {
                        "pdno": "005930",
                        "scope": "domestic",
                        "hldg_qty": "1",
                        "evlu_amt": "285000",
                    }
                ],
                "summary": [
                    {"tot_evlu_amt": "9999960", "dnca_tot_amt": "10000000"}
                ],
            },
            "paper",
        )

        snapshot = self.store.latest()

        self.assertEqual("9714960", snapshot["cash_evaluation_amount"])
        self.assertAlmostEqual(9714960 / 9999960, snapshot["cash_weight"])

    def test_overseas_total_uses_detailed_cash_and_positions_only(self):
        self.store.save_balance(
            {
                "positions": [
                    {
                        "pdno": "AAPL",
                        "scope": "overseas",
                        "currency": "USD",
                        "hldg_qty": "2",
                        "krw_evaluation_amount": "400000",
                    }
                ],
                "summary": [{"tot_evlu_amt": "1000000"}],
                "overseas_summary": [
                    {"frcr_evlu_tota": "999999999", "tot_asst_amt": "999999999"}
                ],
                "overseas_cash": [
                    {"currency": "USD", "amount": "100", "krw_amount": "150000"}
                ],
            },
            "paper",
        )

        snapshot = self.store.latest()

        self.assertEqual("550000", snapshot["overseas_evaluation_amount"])
        self.assertEqual("1550000", snapshot["total_evaluation_amount"])

    def test_snapshot_combines_domestic_and_overseas_krw_totals(self):
        self.store.save_balance(
            {
                "positions": [],
                "summary": [
                    {"tot_evlu_amt": "1000000", "evlu_pfls_smtl_amt": "10000"}
                ],
                "overseas_summary": [
                    {
                        "frcr_evlu_tota": "320000",
                        "tot_asst_amt": "1320000",
                        "tot_evlu_pfls_amt": "-5000",
                    }
                ],
                "overseas_cash": [
                    {
                        "currency": "USD",
                        "name": "미국달러",
                        "amount": "200",
                        "krw_amount": "320000",
                        "exchange_rate": "1600",
                    }
                ],
            },
            "paper",
        )

        snapshot = self.store.latest()

        self.assertEqual("1320000", snapshot["total_evaluation_amount"])
        self.assertEqual("1000000", snapshot["domestic_evaluation_amount"])
        self.assertEqual("320000", snapshot["overseas_evaluation_amount"])
        self.assertEqual("1320000", snapshot["overseas_reported_total_amount"])
        self.assertEqual("USD", snapshot["overseas_currencies"][0]["currency"])
        self.assertEqual("200", snapshot["overseas_currencies"][0]["amount"])
        self.assertEqual("320000", snapshot["overseas_currencies"][0]["krw_amount"])
        self.assertEqual("5000", snapshot["evaluation_profit_loss"])
        self.assertEqual("-5000", snapshot["overseas_profit_loss"])

    def test_history_returns_newest_first_without_positions(self):
        balance = {"positions": [], "summary": []}
        self.store.save_balance(balance, "paper")
        second_id = self.store.save_balance(balance, "paper")

        history = self.store.history()

        self.assertEqual(second_id, history[0]["id"])
        self.assertNotIn("positions", history[0])

    def test_save_and_load_latest_analysis(self):
        snapshot_id = self.store.save_balance({"positions": [], "summary": []}, "paper")
        analysis_id = self.store.save_analysis(
            snapshot_id,
            "gpt-5.4-mini",
            "resp_test",
            {"decision": "hold", "summary": "데이터가 부족합니다."},
        )

        analysis = self.store.latest_analysis()

        self.assertEqual(analysis_id, analysis["id"])
        self.assertEqual(snapshot_id, analysis["snapshot_id"])
        self.assertEqual("hold", analysis["result"]["decision"])

    def test_approval_freezes_proposal_and_creates_audit_event(self):
        snapshot_id = self.store.save_balance({"positions": [], "summary": []}, "paper")
        proposal = {
            "status": "proposed",
            "cash_weight": 1.0,
            "allocations": [],
        }
        analysis_id = self.store.save_analysis(
            snapshot_id,
            "model-a",
            "resp-a",
            {"decision": "review", "proposal": proposal},
        )
        risk_id = self.store.save_risk_evaluation(
            "policy-hash",
            {"evaluation_scope": "proposal"},
            [],
        )

        approval = self.store.approve_proposal(
            analysis_id, risk_id, snapshot_id, proposal
        )

        self.assertEqual(analysis_id, approval["analysis_id"])
        self.assertEqual(proposal, approval["proposal"])
        self.assertEqual(approval, self.store.latest_approval())
        self.assertEqual("proposal.approved", self.store.audit_history()[0]["event_type"])

    def test_analysis_can_only_be_approved_once(self):
        snapshot_id = self.store.save_balance({"positions": [], "summary": []}, "paper")
        analysis_id = self.store.save_analysis(
            snapshot_id, "model", "response", {"decision": "review"}
        )
        risk_id = self.store.save_risk_evaluation("hash", {}, [])
        self.store.approve_proposal(analysis_id, risk_id, snapshot_id, {})

        with self.assertRaisesRegex(ValueError, "이미 승인"):
            self.store.approve_proposal(analysis_id, risk_id, snapshot_id, {})

    def test_order_plan_is_immutable_and_audited(self):
        snapshot_id = self.store.save_balance({"positions": [], "summary": []}, "paper")
        analysis_id = self.store.save_analysis(
            snapshot_id, "model", "response", {"decision": "review"}
        )
        risk_id = self.store.save_risk_evaluation("hash", {}, [])
        approval = self.store.approve_proposal(
            analysis_id, risk_id, snapshot_id, {"allocations": []}
        )
        plan = {
            "status": "DRAFT",
            "orders": [{"symbol": "005930", "quantity": 1}],
            "blockers": [],
        }

        saved = self.store.save_order_plan(approval["id"], snapshot_id, plan)

        self.assertEqual(plan, saved["plan"])
        self.assertEqual(saved, self.store.latest_order_plan())
        event = self.store.audit_history()[0]
        self.assertEqual("order_plan.created", event["event_type"])
        self.assertEqual(1, event["payload"]["order_count"])
        with self.assertRaisesRegex(ValueError, "이미 주문 계획"):
            self.store.save_order_plan(approval["id"], snapshot_id, plan)

    def test_a_run_keeps_why_each_attempt_was_sent_back(self):
        """A live run spent all eight attempts and failed after 22 minutes, and
        the reasons were gone: the retry callbacks took the error and dropped
        it. Whether the model was stuck on one thing or working through
        different ones was unanswerable afterwards."""
        operation_id = self.store.start_operation("shadow-run")

        self.store.record_analysis_retry(
            operation_id, 1, "모든 목표 수량이 현재 보유 수량과 모두 같습니다.", "format"
        )
        self.store.record_analysis_retry(
            operation_id, 2, "종목 비중 한도를 초과했습니다.", "risk"
        )

        retries = [
            event
            for event in self.store.audit_history()
            if event["event_type"] == "analysis.retry"
        ]
        self.assertEqual([2, 1], [event["payload"]["attempt"] for event in retries])
        self.assertEqual(["risk", "format"], [e["payload"]["kind"] for e in retries])
        self.assertIn("보유 수량과 모두 같습니다", retries[1]["payload"]["reason"])

    def test_a_retry_reason_is_stored_but_bounded(self):
        operation_id = self.store.start_operation("shadow-run")

        self.store.record_analysis_retry(operation_id, 1, "가" * 900, "format")

        event = self.store.audit_history()[0]
        self.assertEqual(500, len(event["payload"]["reason"]))

    def test_an_order_carries_the_name_of_what_it_buys(self):
        """The order row stores only the code, so the page could show only the
        code - fine for a handful of American tickers, unreadable for 069500.
        The plan the order came from knew the name all along."""
        snapshot_id = self.store.save_balance(
            {"positions": [], "summary": []}, "paper"
        )
        analysis_id = self.store.save_analysis(
            snapshot_id, "model", "response", {"decision": "review"}
        )
        risk_id = self.store.save_risk_evaluation("hash", {}, [])
        approval = self.store.approve_proposal(
            analysis_id, risk_id, snapshot_id, {"allocations": []}
        )
        order_plan = self.store.save_order_plan(
            approval["id"],
            snapshot_id,
            {
                "status": "DRAFT",
                "orders": [
                    {
                        "symbol": "069500",
                        "name": "KODEX 200",
                        "base_price": "108865",
                        "quantity": 2,
                    }
                ],
                "blockers": [],
            },
        )
        orders = order_plan["plan"]["orders"]
        orders[0].update(
            {
                "idempotency_key": "b" * 64,
                "market": "KRX",
                "currency": "KRW",
                "side": "BUY",
                "limit_price": "108865",
                "reference_price": "108865",
                "minimum_price": "103000",
                "maximum_price": "114000",
                "max_price_deviation_rate": 0.05,
            }
        )
        self.store.approve_execution(order_plan["id"], risk_id, orders)

        saved = self.store.order_history()[0]

        self.assertEqual("069500", saved["symbol"])
        self.assertEqual("KODEX 200", saved["name"])

    def test_execution_approval_is_immutable_and_audited(self):
        snapshot_id = self.store.save_balance({"positions": [], "summary": []}, "paper")
        analysis_id = self.store.save_analysis(
            snapshot_id, "model", "response", {"decision": "review"}
        )
        risk_id = self.store.save_risk_evaluation("hash", {}, [])
        proposal_approval = self.store.approve_proposal(
            analysis_id, risk_id, snapshot_id, {"allocations": []}
        )
        order_plan = self.store.save_order_plan(
            proposal_approval["id"],
            snapshot_id,
            {
                "status": "DRAFT",
                "orders": [{"base_price": "10000", "quantity": 2}],
                "blockers": [],
            },
        )

        orders = order_plan["plan"]["orders"]
        orders[0].update(
            {
                "idempotency_key": "a" * 64,
                "symbol": "005930",
                "market": "KRX",
                "currency": "KRW",
                "side": "BUY",
                "limit_price": "10000",
                "reference_price": "10000",
                "minimum_price": "9500",
                "maximum_price": "10500",
                "max_price_deviation_rate": 0.05,
            }
        )
        approval = self.store.approve_execution(order_plan["id"], risk_id, orders)

        self.assertEqual(order_plan["id"], approval["order_plan_id"])
        self.assertEqual(approval, self.store.latest_execution_approval())
        self.assertEqual("order_execution.approved", self.store.audit_history()[0]["event_type"])
        metrics = self.store.trading_activity_metrics()
        self.assertEqual(0, metrics["submitted_order_count"])
        self.assertEqual(0.0, metrics["submitted_turnover_notional"])
        self.assertEqual(
            {"submitted_order_count", "submitted_turnover_notional"},
            set(metrics),
        )
        saved_order = self.store.order_history()[0]
        self.assertEqual("RISK_APPROVED", saved_order["state"])
        self.assertEqual("005930", saved_order["symbol"])
        submitting = self.store.transition_order(
            saved_order["id"], "RISK_APPROVED", "SUBMITTING"
        )
        self.assertIsNotNone(submitting["submission_started_at"])
        self.assertEqual(0, self.store.trading_activity_metrics()["submitted_order_count"])
        submitted = self.store.transition_order(
            saved_order["id"],
            "SUBMITTING",
            "SUBMITTED",
            broker_order_number="12345",
        )
        self.assertEqual("SUBMITTING", submitting["state"])
        self.assertEqual("SUBMITTED", submitted["state"])
        self.assertEqual("12345", submitted["broker_order_number"])
        metrics = self.store.trading_activity_metrics()
        self.assertEqual(1, metrics["submitted_order_count"])
        self.assertEqual(20000.0, metrics["submitted_turnover_notional"])
        reconciled = self.store.reconcile_order(
            submitted["id"],
            "SUBMITTED",
            "PARTIALLY_FILLED",
            filled_quantity=1,
            average_fill_price="10100",
        )
        self.assertEqual("PARTIALLY_FILLED", reconciled["state"])
        self.assertEqual(1, reconciled["filled_quantity"])
        self.assertEqual("10100", reconciled["average_fill_price"])
        filled = self.store.reconcile_order(
            submitted["id"],
            "PARTIALLY_FILLED",
            "FILLED",
            filled_quantity=2,
            average_fill_price="10050",
        )
        self.assertEqual("FILLED", filled["state"])
        with self.assertRaisesRegex(ValueError, "이미 실행 승인"):
            self.store.approve_execution(order_plan["id"], risk_id, orders)

    def test_new_execution_approval_supersedes_only_unsubmitted_waiting_orders(self):
        old_order_id = self._create_risk_approved_order("c" * 64)
        snapshot_id = self.store.save_balance({"positions": [], "summary": []}, "paper")
        analysis_id = self.store.save_analysis(
            snapshot_id, "model", "new-response", {"decision": "review"}
        )
        risk_id = self.store.save_risk_evaluation("new-hash", {}, [])
        proposal = self.store.approve_proposal(
            analysis_id, risk_id, snapshot_id, {"allocations": []}
        )
        plan = self.store.save_order_plan(
            proposal["id"],
            snapshot_id,
            {"status": "DRAFT", "orders": [], "blockers": []},
        )
        new_order = {
            "idempotency_key": "d" * 64,
            "symbol": "000660",
            "market": "KRX",
            "currency": "KRW",
            "side": "BUY",
            "quantity": 1,
            "limit_price": "20000",
            "reference_price": "20000",
            "base_price": "20000",
            "minimum_price": "19000",
            "maximum_price": "21000",
            "max_price_deviation_rate": 0.05,
        }

        self.store.approve_execution(plan["id"], risk_id, [new_order])

        orders = {order["id"]: order for order in self.store.order_history()}
        self.assertEqual("CANCELED", orders[old_order_id]["state"])
        self.assertEqual(
            ["RISK_APPROVED"],
            [
                order["state"]
                for order in orders.values()
                if order["order_plan_id"] == plan["id"]
            ],
        )
        self.assertEqual(1, self.store.replaceable_pending_order_count())
        self.assertEqual(0, self.store.non_replaceable_open_order_count())
        self.assertEqual({plan["id"]}, self.store.active_order_plan_ids())
        replacement_event = next(
            event
            for event in self.store.audit_history()
            if event["entity_id"] == old_order_id
            and event["event_type"] == "order.state_changed"
        )
        self.assertEqual(
            "superseded_by_order_plan", replacement_event["payload"]["reason"]
        )

    def test_new_execution_approval_does_not_replace_an_order_being_submitted(self):
        old_order_id = self._create_risk_approved_order("e" * 64)
        self.store.transition_order(old_order_id, "RISK_APPROVED", "SUBMITTING")
        snapshot_id = self.store.save_balance({"positions": [], "summary": []}, "paper")
        analysis_id = self.store.save_analysis(
            snapshot_id, "model", "new-response", {"decision": "review"}
        )
        risk_id = self.store.save_risk_evaluation("new-hash", {}, [])
        proposal = self.store.approve_proposal(
            analysis_id, risk_id, snapshot_id, {"allocations": []}
        )
        plan = self.store.save_order_plan(
            proposal["id"],
            snapshot_id,
            {"status": "DRAFT", "orders": [], "blockers": []},
        )
        new_order = {
            "idempotency_key": "f" * 64,
            "symbol": "000660",
            "market": "KRX",
            "currency": "KRW",
            "side": "BUY",
            "quantity": 1,
            "limit_price": "20000",
            "reference_price": "20000",
            "base_price": "20000",
            "minimum_price": "19000",
            "maximum_price": "21000",
            "max_price_deviation_rate": 0.05,
        }

        with self.assertRaisesRegex(ValueError, "KIS에 전송"):
            self.store.approve_execution(plan["id"], risk_id, [new_order])

        orders = self.store.order_history()
        self.assertEqual("SUBMITTING", next(
            order["state"] for order in orders if order["id"] == old_order_id
        ))
        self.assertIsNone(self.store.execution_approval_for_plan(plan["id"]))

    def test_stale_submitting_order_is_quarantined_as_unknown(self):
        order_id = self._create_risk_approved_order()
        self.store.transition_order(order_id, "RISK_APPROVED", "SUBMITTING")
        with self.store._connect() as connection:
            connection.execute(
                "UPDATE broker_orders SET submission_started_at = ? WHERE id = ?",
                ((datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(), order_id),
            )

        recovered = self.store.quarantine_stale_submitting_orders(
            stale_after=timedelta(minutes=5)
        )

        self.assertEqual([order_id], [order["id"] for order in recovered])
        self.assertEqual("UNKNOWN", recovered[0]["state"])
        self.assertEqual(1, self.store.unresolved_order_count())

    def test_order_price_check_is_persisted_without_submitting(self):
        order_id = self._create_risk_approved_order()

        checked = self.store.record_order_price_check(
            order_id,
            allowed=False,
            current_price="10600",
            reason="현재가가 AI 허용 범위 밖입니다.",
        )

        self.assertEqual("RISK_APPROVED", checked["state"])
        self.assertEqual("BLOCKED", checked["price_check_status"])
        self.assertEqual("10600", checked["last_checked_price"])
        self.assertIn("허용 범위", checked["price_check_reason"])
        self.assertEqual(
            "order.price_checked",
            self.store.audit_history()[0]["event_type"],
        )

    def test_previous_approved_and_submitted_orders_can_be_canceled(self):
        approved_id = self._create_risk_approved_order()
        canceled = self.store.transition_order(approved_id, "RISK_APPROVED", "CANCELED")

        self.assertEqual("CANCELED", canceled["state"])

        submitted_id = self._create_risk_approved_order("c" * 64)
        self.store.transition_order(submitted_id, "RISK_APPROVED", "SUBMITTING")
        self.store.transition_order(
            submitted_id,
            "SUBMITTING",
            "SUBMITTED",
            broker_order_number="12345",
            broker_order_org_number="00123",
        )
        cancel_requested = self.store.transition_order(
            submitted_id, "SUBMITTED", "CANCEL_REQUESTED"
        )

        self.assertEqual("CANCEL_REQUESTED", cancel_requested["state"])
        self.assertEqual("00123", cancel_requested["broker_order_org_number"])
        self.assertIsNotNone(cancel_requested["cancellation_requested_at"])
        self.assertEqual(1, self.store.open_order_count())

    def test_order_submission_control_defaults_enabled_and_records_changes(self):
        self.assertTrue(self.store.order_submission_control()["orders_enabled"])

        control = self.store.set_order_submission_enabled(False)

        self.assertFalse(control["orders_enabled"])
        self.assertEqual(
            "order_submission.disabled", self.store.audit_history()[0]["event_type"]
        )

    def test_analysis_history_returns_newest_first(self):
        snapshot_id = self.store.save_balance({"positions": [], "summary": []}, "paper")
        first_id = self.store.save_analysis(
            snapshot_id, "model-a", "resp-a", {"decision": "hold"}
        )
        second_id = self.store.save_analysis(
            snapshot_id, "model-b", "resp-b", {"decision": "review"}
        )

        history = self.store.analysis_history(limit=1)

        self.assertEqual(1, len(history))
        self.assertEqual(second_id, history[0]["id"])
        self.assertNotEqual(first_id, history[0]["id"])

    def test_snapshot_and_analysis_create_audit_events(self):
        snapshot_id = self.store.save_balance(
            {"positions": [{"hldg_qty": "2"}], "summary": []}, "paper"
        )
        analysis_id = self.store.save_analysis(
            snapshot_id,
            "model-a",
            "resp-a",
            {"decision": "hold", "confidence": 0.8},
        )

        events = self.store.audit_history()

        self.assertEqual(["ai_analysis.saved", "account_snapshot.saved"], [
            event["event_type"] for event in events
        ])
        self.assertEqual(analysis_id, events[0]["entity_id"])
        self.assertEqual(snapshot_id, events[0]["payload"]["snapshot_id"])
        self.assertEqual(1, events[1]["payload"]["position_count"])

    def test_audit_history_applies_limit(self):
        self.store.save_balance({"positions": [], "summary": []}, "paper")
        self.store.save_balance({"positions": [], "summary": []}, "paper")

        events = self.store.audit_history(limit=1)

        self.assertEqual(1, len(events))
        self.assertEqual(2, events[0]["entity_id"])

    def test_health_reports_stale_snapshot(self):
        now = datetime(2026, 7, 1, 3, 0, tzinfo=timezone.utc)
        self.store.save_balance(
            {"positions": [], "summary": []},
            "paper",
            captured_at=now - timedelta(minutes=31),
        )

        health = self.store.health(now=now)

        self.assertEqual("stale", health["status"])
        self.assertEqual(1860, health["snapshot_age_seconds"])

    def test_health_requires_analysis_for_latest_snapshot(self):
        now = datetime(2026, 7, 1, 3, 0, tzinfo=timezone.utc)
        snapshot_id = self.store.save_balance(
            {"positions": [], "summary": []}, "paper", captured_at=now
        )

        self.assertEqual("awaiting_analysis", self.store.health(now=now)["status"])

        self.store.save_analysis(snapshot_id, "model", "resp", {"decision": "hold"})
        self.assertEqual("ready", self.store.health(now=now)["status"])

    def test_save_and_load_risk_evaluation(self):
        evaluation_id = self.store.save_risk_evaluation(
            "policy-hash",
            {"cash_weight": 0.9},
            [{"code": "max_turnover", "message": "회전율 초과"}],
        )

        evaluation = self.store.latest_risk_evaluation()
        events = self.store.audit_history()

        self.assertEqual(evaluation_id, evaluation["id"])
        self.assertFalse(evaluation["passed"])
        self.assertEqual("max_turnover", evaluation["violations"][0]["code"])
        self.assertEqual("risk_evaluation.completed", events[0]["event_type"])
        self.assertEqual(["max_turnover"], events[0]["payload"]["violation_codes"])

    def test_save_and_load_research_context(self):
        context = {
            "captured_at": "2026-07-01T09:00:00+09:00",
            "items": [{"category": "fx"}, {"category": "news"}],
        }

        context_id = self.store.save_research_context(context)
        saved = self.store.latest_research_context()
        event = self.store.audit_history()[0]

        self.assertEqual(context_id, saved["id"])
        self.assertEqual(context, saved["content"])
        self.assertEqual("research_context.saved", event["event_type"])
        self.assertEqual(["fx", "news"], event["payload"]["categories"])

    def test_operation_run_tracks_successful_workflow(self):
        run_id = self.store.start_operation("shadow-run")
        snapshot_id = self.store.save_balance({"positions": [], "summary": []}, "paper")
        self.store.update_operation(run_id, "analyzing", snapshot_id=snapshot_id)
        analysis_id = self.store.save_analysis(
            snapshot_id, "model", "response", {"decision": "hold"}
        )
        self.store.complete_operation(run_id, analysis_id=analysis_id)

        run = self.store.latest_operation()

        self.assertEqual(run_id, run["id"])
        self.assertEqual("completed", run["status"])
        self.assertEqual("completed", run["stage"])
        self.assertEqual(snapshot_id, run["snapshot_id"])
        self.assertEqual(analysis_id, run["analysis_id"])
        self.assertIsNotNone(run["completed_at"])

    def test_completed_plan_analysis_ids_exclude_intermediate_revisions(self):
        snapshot_id = self.store.save_balance(
            {"positions": [], "summary": []}, "paper"
        )
        intermediate_id = self.store.save_analysis(
            snapshot_id, "model", "intermediate", {"decision": "rebalance"}
        )
        final_id = self.store.save_analysis(
            snapshot_id, "model", "final", {"decision": "rebalance"}
        )
        completed_id = self.store.start_operation("shadow-run")
        self.store.update_operation(
            completed_id, "risk_checking", analysis_id=intermediate_id
        )
        self.store.complete_operation(completed_id, analysis_id=final_id)
        canceled_id = self.store.start_operation("automated-run")
        self.store.update_operation(
            canceled_id, "risk_checking", analysis_id=intermediate_id
        )
        self.store.cancel_operation(canceled_id)

        analysis_ids = self.store.completed_plan_analysis_ids()

        self.assertEqual({final_id}, analysis_ids)

    def test_operation_run_tracks_failure(self):
        run_id = self.store.start_operation("shadow-run")

        self.store.update_operation(run_id, "collecting_snapshot")
        self.store.fail_operation(run_id, "KIS 잔고 조회 실패")

        run = self.store.operation_history(limit=1)[0]
        self.assertEqual("failed", run["status"])
        self.assertEqual("collecting_snapshot", run["stage"])
        self.assertEqual("KIS 잔고 조회 실패", run["error"])

    def test_latest_operation_prefers_running_plan_over_monitor(self):
        planning_id = self.store.start_operation("shadow-run")
        monitor_id = self.store.start_operation("monitor")

        latest = self.store.latest_operation()

        self.assertEqual(planning_id, latest["id"])
        self.assertNotEqual(monitor_id, latest["id"])

    def test_latest_operation_keeps_failed_plan_visible_after_monitor(self):
        planning_id = self.store.start_operation("shadow-run")
        self.store.update_operation(planning_id, "analyzing")
        self.store.fail_operation(planning_id, "invalid response")
        monitor_id = self.store.start_operation("monitor")
        self.store.complete_operation(monitor_id)

        latest = self.store.latest_operation()

        self.assertEqual(planning_id, latest["id"])
        self.assertEqual("failed", latest["status"])

    def test_operation_run_tracks_cancellation(self):
        run_id = self.store.start_operation("shadow-run")
        self.store.update_operation(run_id, "analyzing")

        self.store.cancel_operation(run_id)

        run = self.store.latest_operation()
        self.assertEqual("canceled", run["status"])
        self.assertEqual("canceled", run["stage"])
        self.assertIsNotNone(run["completed_at"])
        self.assertIsNone(run["error"])

if __name__ == "__main__":
    unittest.main()
