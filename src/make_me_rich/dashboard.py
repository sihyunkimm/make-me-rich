from __future__ import annotations

import hashlib
import json
import os
import tomllib
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any
from urllib.parse import parse_qs, urlparse

from make_me_rich.account_sync import (
    collect_account_snapshot,
    enrich_snapshot_valuation,
)
from make_me_rich.config import ConfigError, KisSettings
from make_me_rich.execution import (
    build_order_draft,
    build_order_risk_plan,
)
from make_me_rich.kis import KisApiError, KisClient
from make_me_rich.market_data import (
    add_fx_valuation,
    add_market_context,
    carry_price_trend,
)
from make_me_rich.order_cleanup import cancel_active_orders
from make_me_rich.order_submission import submit_ready_orders
from make_me_rich.reconciliation import reconcile_paper_orders
from make_me_rich.risk import RiskEngine, RiskPolicy, build_proposal_risk_plan
from make_me_rich.storage import SnapshotStore


WEB_ROOT = Path(__file__).parent / "web"
#: Assets served with a content fingerprint, keyed by request path.
FINGERPRINTED_ASSETS = {
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
}
_asset_fingerprints: dict[str, tuple[int, str]] = {}
_asset_fingerprint_lock = Lock()


def asset_fingerprint(filename: str) -> str:
    """Short content hash for a web asset, recomputed when the file changes.

    Fingerprinting the URL is what makes a long cache lifetime safe: editing an
    asset changes its hash, so the browser requests a URL it has never seen
    instead of replaying a stale copy. Hashing is memoized against the file's
    modification time so a page load does not re-read every asset.
    """
    path = WEB_ROOT / filename
    modified_at = path.stat().st_mtime_ns
    with _asset_fingerprint_lock:
        cached = _asset_fingerprints.get(filename)
        if cached and cached[0] == modified_at:
            return cached[1]
    digest = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    with _asset_fingerprint_lock:
        _asset_fingerprints[filename] = (modified_at, digest)
    return digest


def render_index_document() -> bytes:
    """The dashboard page with each asset reference pinned to its content hash."""
    html = (WEB_ROOT / "index.html").read_text(encoding="utf-8")
    for request_path, (filename, _) in FINGERPRINTED_ASSETS.items():
        html = html.replace(
            f'"{request_path}"', f'"{request_path}?v={asset_fingerprint(filename)}"'
        )
    return html.encode("utf-8")


APPROVAL_SNAPSHOT_MAX_AGE_MINUTES = 30
STALE_OPERATION_MAX_AGE_MINUTES = 30

EDITABLE_RISK_POLICY_FIELDS = {
    "max_position_weight": "ratio",
    "max_country_weight": "ratio",
    "max_currency_weight": "ratio",
    "min_cash_weight": "ratio",
    "max_daily_turnover": "ratio",
    "max_orders_per_trading_day": "integer",
    "max_quote_age_minutes": "integer",
    "require_fresh_quote": "boolean",
    "require_source_attribution": "boolean",
}

INVESTMENT_APPETITE_PRESETS = {
    "stable": {
        "max_position_weight": 0.10,
        "max_country_weight": 0.60,
        "max_currency_weight": 0.70,
        "min_cash_weight": 0.15,
        "max_daily_turnover": 0.10,
    },
    "default": {
        "max_position_weight": 0.15,
        "max_country_weight": 0.75,
        "max_currency_weight": 0.80,
        "min_cash_weight": 0.05,
        "max_daily_turnover": 0.20,
    },
    "aggressive": {
        "max_position_weight": 0.30,
        "max_country_weight": 1.00,
        "max_currency_weight": 1.00,
        "min_cash_weight": 0.00,
        "max_daily_turnover": 0.50,
    },
}


class DashboardServer(ThreadingHTTPServer):
    def __init__(
        self,
        address: tuple[str, int],
        store: SnapshotStore,
        risk_policy: Path,
        env_file: Path,
        shadow_runner: Callable[[str, Event], None],
    ) -> None:
        super().__init__(address, DashboardHandler)
        self.store = store
        self.risk_policy = risk_policy
        self.env_file = env_file
        self.shadow_runner = shadow_runner
        self._shadow_lock = Lock()
        self._shadow_active = False
        self._shadow_cancel_event: Event | None = None
        self._recover_stale_operations()

    def _recover_stale_operations(self) -> None:
        now = datetime.now(timezone.utc)
        for operation in self.store.operation_history(100):
            if operation.get("status") != "running":
                continue
            try:
                started_at = datetime.fromisoformat(
                    str(operation["started_at"])
                ).astimezone(timezone.utc)
            except (KeyError, TypeError, ValueError):
                continue
            if now - started_at <= timedelta(
                minutes=STALE_OPERATION_MAX_AGE_MINUTES
            ):
                continue
            self.store.fail_operation(
                int(operation["id"]),
                "이전 계획 생성이 중단되어 새 계획을 만들 수 있도록 정리했습니다.",
            )

    def start_shadow_run(self, user_request: str = "") -> bool:
        with self._shadow_lock:
            if self._shadow_active:
                return False
            self._shadow_active = True
            cancel_event = Event()
            self._shadow_cancel_event = cancel_event
            Thread(
                target=self._run_shadow,
                args=(user_request, cancel_event),
                daemon=True,
            ).start()
            return True

    def cancel_shadow_run(self) -> bool:
        with self._shadow_lock:
            if self._shadow_active and self._shadow_cancel_event is not None:
                # A live run stops by asking its own thread to unwind, which is
                # what writes the row. Ending the row from here instead would
                # leave that thread spending KIS calls on a plan the page has
                # already been told was canceled.
                self._shadow_cancel_event.set()
                return True
            # No thread owns the run the page is showing, so the process that
            # started it died mid-stage. `latest_operation` sorts a running
            # shadow-run ahead of everything else, so that row stays on screen
            # for good, and the only control it offers is this one. Nothing is
            # left to interrupt - just close the row it is stuck on.
            operation = self.store.latest_operation()
            if (
                not operation
                or operation.get("command") != "shadow-run"
                or operation.get("status") != "running"
            ):
                return False
            self.store.cancel_operation(int(operation["id"]))
            return True

    def is_shadow_active(self) -> bool:
        with self._shadow_lock:
            return self._shadow_active

    def _run_shadow(
        self,
        user_request: str = "",
        cancel_event: Event | None = None,
    ) -> None:
        active_event = cancel_event or Event()
        try:
            self.shadow_runner(user_request, active_event)
        except Exception:
            pass
        finally:
            with self._shadow_lock:
                self._shadow_active = False
                if self._shadow_cancel_event is active_event:
                    self._shadow_cancel_event = None


class DashboardHandler(BaseHTTPRequestHandler):
    server: DashboardServer

    @staticmethod
    def _limit_param(query: str, default: int) -> int:
        """Read the `limit` query parameter, falling back to `default`.

        A missing, blank, or non-numeric value yields `default`, matching the
        behavior every list endpoint relied on before this was shared.
        """
        values = parse_qs(query).get("limit")
        if not values:
            return default
        try:
            return int(values[0])
        except ValueError:
            return default

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/health":
            self._send_json(self.server.store.health())
            return
        if parsed.path == "/api/risk/latest":
            self._send_json(self.server.store.latest_risk_evaluation())
            return
        if parsed.path == "/api/risk-policy":
            self._send_json(self._risk_policy_payload())
            return
        if parsed.path == "/api/approvals/latest":
            self._send_json(self.server.store.latest_approval())
            return
        if parsed.path == "/api/portfolio-plans":
            self._send_json(
                self._portfolio_plan_options_payload(
                    self._limit_param(parsed.query, 20)
                )
            )
            return
        if parsed.path == "/api/execution-approvals/latest":
            self._send_json(self.server.store.latest_execution_approval())
            return
        if parsed.path == "/api/orders":
            self._send_json(
                self.server.store.order_history(self._limit_param(parsed.query, 50))
            )
            return
        if parsed.path == "/api/order-control":
            self._send_json(self.server.store.order_submission_control())
            return
        if parsed.path == "/api/research/latest":
            self._send_json(self.server.store.latest_research_context())
            return
        if parsed.path == "/api/operations/latest":
            self._send_json(self.server.store.latest_operation())
            return
        if parsed.path == "/api/operations":
            self._send_json(
                self.server.store.operation_history(
                    self._limit_param(parsed.query, 20)
                )
            )
            return
        if parsed.path == "/api/snapshots/latest":
            self._send_json(self.server.store.latest())
            return
        if parsed.path == "/api/snapshots":
            self._send_json(
                self.server.store.history(self._limit_param(parsed.query, 20))
            )
            return
        if parsed.path == "/api/analyses/latest":
            self._send_json(self.server.store.latest_analysis())
            return
        if parsed.path == "/api/analyses":
            self._send_json(
                self.server.store.analysis_history(
                    self._limit_param(parsed.query, 20)
                )
            )
            return
        if parsed.path == "/api/audit":
            self._send_json(
                self.server.store.audit_history(self._limit_param(parsed.query, 50))
            )
            return
        if parsed.path == "/":
            # Revalidate every load so a rebuilt page is never missed; the page
            # itself carries the fingerprints that let the assets be cached.
            self._send_bytes(
                render_index_document(),
                "text/html; charset=utf-8",
                cache_control="no-cache",
            )
            return
        asset = FINGERPRINTED_ASSETS.get(parsed.path)
        if asset:
            filename, content_type = asset
            fingerprinted = parse_qs(parsed.query).get("v")
            self._send_bytes(
                (WEB_ROOT / filename).read_bytes(),
                content_type,
                # Only a fingerprinted URL may be cached: its content cannot
                # change without the URL changing too. A bare path might be
                # anything later, so it must be revalidated.
                cache_control=(
                    "public, max-age=31536000, immutable"
                    if fingerprinted
                    else "no-cache"
                ),
            )
            return
        self.send_error(404)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path not in {
            "/api/order-control",
            "/api/orders/cancel",
            "/api/orders/reconcile",
            "/api/orders/submit",
            "/api/order-plans/preview",
            "/api/account/sync",
            "/api/operations/shadow-run",
            "/api/operations/shadow-run/cancel",
            "/api/portfolio-changes/approve",
            "/api/risk-policy",
        }:
            self.send_error(404)
            return
        try:
            content_type = (
                self.headers.get("Content-Type", "")
                .split(";", 1)[0]
                .strip()
                .lower()
            )
            if content_type != "application/json":
                raise ValueError("application/json 요청만 허용됩니다.")
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > 1024:
                raise ValueError("요청 본문 크기가 올바르지 않습니다.")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if parsed.path == "/api/operations/shadow-run/cancel":
                if not self.server.cancel_shadow_run():
                    self._send_json(
                        {"error": "취소할 계획 생성 작업이 없습니다."},
                        status=409,
                    )
                    return
                self._send_json(
                    {"status": "accepted", "command": "shadow-run-cancel"},
                    status=202,
                )
                return
            if parsed.path == "/api/operations/shadow-run":
                user_request = payload.get("user_request", "")
                if not isinstance(user_request, str) or len(user_request) > 600:
                    raise ValueError("AI 요청사항은 600자 이내의 문장으로 입력해 주세요.")
                if not self.server.start_shadow_run(user_request.strip()):
                    self._send_json(
                        {"error": "이미 계획을 만들고 있습니다."},
                        status=409,
                    )
                    return
                self._send_json(
                    {"status": "accepted", "command": "shadow-run"}, status=202
                )
                return
            if parsed.path == "/api/order-plans/preview":
                analysis_id = payload.get("analysis_id")
                if isinstance(analysis_id, bool) or not isinstance(analysis_id, int):
                    raise ValueError("analysis_id가 필요합니다.")
                result = self._preview_order_plan(analysis_id)
            elif parsed.path == "/api/portfolio-changes/approve":
                analysis_id = payload.get("analysis_id")
                if isinstance(analysis_id, bool) or not isinstance(analysis_id, int):
                    raise ValueError("analysis_id가 필요합니다.")
                result = self._approve_portfolio_change(analysis_id)
            elif parsed.path == "/api/account/sync":
                result = self._sync_account()
            elif parsed.path == "/api/risk-policy":
                result = self._update_risk_policy(payload)
            elif parsed.path == "/api/orders/reconcile":
                result = self._reconcile_orders()
            elif parsed.path == "/api/orders/cancel":
                result = self._cancel_orders(payload.get("order_ids"))
            elif parsed.path == "/api/orders/submit":
                result = self._submit_ready_orders()
            elif parsed.path == "/api/order-control":
                enabled = payload.get("orders_enabled")
                if not isinstance(enabled, bool):
                    raise ValueError("orders_enabled 불리언 값이 필요합니다.")
                result = self.server.store.set_order_submission_enabled(enabled)
        except (
            UnicodeDecodeError,
            json.JSONDecodeError,
            ValueError,
            ConfigError,
            KisApiError,
        ) as exc:
            self._send_json({"error": str(exc)}, status=400)
            return
        self._send_json(result, status=201)

    def _approve_portfolio_change(self, analysis_id: int) -> dict[str, object]:
        control = self.server.store.order_submission_control()
        if not control["orders_enabled"]:
            raise ValueError("신규 주문이 중지되어 변경을 승인할 수 없습니다.")
        if self._non_replaceable_order_count(control) > 0:
            raise ValueError(
                "이미 KIS에 전송된 주문 또는 미확정 주문을 먼저 취소·확인해야 "
                "변경을 승인할 수 있습니다."
            )
        replaceable_order_count = int(
            control.get("replaceable_pending_order_count", 0)
        )

        approval = self.server.store.approval_for_analysis(analysis_id)
        if not approval:
            approval = self._approve_latest_proposal(analysis_id)
        order_plan = self.server.store.order_plan_for_approval(approval["id"])
        if not order_plan:
            raise ValueError("승인에 연결된 주문 계획을 찾을 수 없습니다.")

        execution_approval = self.server.store.execution_approval_for_plan(
            order_plan["id"]
        )
        execution_created = False
        if order_plan["status"] == "DRAFT" and not execution_approval:
            execution_approval = self._approve_order_execution(order_plan["id"])
            execution_created = True
        return {
            "proposal_approval": approval,
            "order_plan": order_plan,
            "execution_approval": execution_approval,
            "superseded_order_count": (
                replaceable_order_count if execution_created else 0
            ),
        }

    def _portfolio_plan_options_payload(
        self, limit: int = 20
    ) -> list[dict[str, object]]:
        safe_limit = max(1, min(limit, 100))
        latest_risk = self.server.store.latest_risk_evaluation()
        latest_snapshot = self.server.store.latest()
        active_order_plan_ids = self.server.store.active_order_plan_ids()
        completed_plan_analysis_ids = (
            self.server.store.completed_plan_analysis_ids()
        )
        options: list[dict[str, object]] = []
        for analysis in self.server.store.analysis_history(safe_limit):
            proposal = (analysis.get("result") or {}).get("proposal") or {}
            if proposal.get("status") != "proposed":
                continue
            approval = self.server.store.approval_for_analysis(analysis["id"])
            if (
                not approval
                and analysis["id"] not in completed_plan_analysis_ids
            ):
                continue
            order_plan = (
                self.server.store.order_plan_for_approval(approval["id"])
                if approval
                else None
            )
            execution_approval = (
                self.server.store.execution_approval_for_plan(order_plan["id"])
                if order_plan
                else None
            )
            reference_snapshot = self.server.store.get_snapshot(
                analysis["snapshot_id"]
            )
            unapprovable_reason = self._unapprovable_reason(
                order_plan,
                execution_approval,
                active_order_plan_ids,
                reference_snapshot,
                latest_snapshot,
            )
            if approval:
                risk = self.server.store.get_risk_evaluation(
                    approval["risk_evaluation_id"]
                )
            else:
                risk_plan = latest_risk.get("plan", {}) if latest_risk else {}
                risk = (
                    latest_risk
                    if risk_plan.get("analysis_id") == analysis["id"]
                    else None
                )
            options.append(
                {
                    "analysis": analysis,
                    "risk": risk,
                    "proposal_approval": approval,
                    "order_plan": order_plan,
                    "execution_approval": execution_approval,
                    "approvable": unapprovable_reason is None,
                    "unapprovable_reason": unapprovable_reason,
                    "positions": self._plan_position_summary(
                        reference_snapshot, proposal
                    ),
                }
            )
        return options

    @staticmethod
    def _plan_position_summary(
        snapshot: dict[str, object] | None, proposal: dict[str, object]
    ) -> list[dict[str, object]]:
        """Just enough of the account a plan was built on to price it.

        The page shows what reaching each target costs, which is a distance from
        the holdings the plan was built against - not from the newest snapshot,
        whose holdings may already differ, and which is why every plan but the
        very newest showed its targets with no money attached. Whole snapshots
        for twenty plans are a third of a megabyte per poll, so only the rows
        the proposal names or the account actually holds travel, and only the
        three fields that go into the arithmetic.
        """
        named = {
            str(allocation.get("symbol") or "")
            for allocation in proposal.get("allocations") or []
        }
        summary: list[dict[str, object]] = []
        for position in (snapshot or {}).get("positions") or []:
            symbol = str(position.get("pdno") or "")
            try:
                held = float(position.get("hldg_qty") or 0)
            except (TypeError, ValueError):
                held = 0.0
            if not symbol or (held == 0 and symbol not in named):
                continue
            market_data = position.get("market_data") or {}
            summary.append(
                {
                    "pdno": symbol,
                    "prdt_name": position.get("prdt_name"),
                    "hldg_qty": position.get("hldg_qty"),
                    "market_data": {
                        "base_price": market_data.get("base_price"),
                        "price": market_data.get("price"),
                    },
                }
            )
        return summary

    @staticmethod
    def _unapprovable_reason(
        order_plan: dict[str, object] | None,
        execution_approval: dict[str, object] | None,
        active_order_plan_ids: set[int],
        reference_snapshot: dict[str, object] | None,
        latest_snapshot: dict[str, object] | None,
    ) -> str | None:
        """Why this plan can no longer be approved, or None while it still can.

        Each of these used to drop the plan from the list instead. That left the
        page announcing a finished run with nothing to show for it, and no way
        at all to look back at an order set that had already been approved and
        filled - the approval itself became invisible the moment it settled.

        The account rule is asked of the approval path rather than restated, so
        the list cannot promise an approval the server will refuse - or refuse
        one it would have taken, which is what the page did on its own: it
        required the plan's snapshot to still be the newest one, while a first
        approval happily rebuilds the draft against a newer one.
        """
        if execution_approval:
            if order_plan and int(order_plan["id"]) in active_order_plan_ids:
                return None
            return "이미 승인해 실행이 끝난 계획입니다."
        if order_plan and order_plan.get("status") == "BLOCKED":
            return "리스크 검사에서 차단된 계획입니다."
        try:
            if order_plan:
                DashboardHandler._ensure_account_state_current(
                    reference_snapshot, latest_snapshot, "계획"
                )
            else:
                DashboardHandler._planning_snapshot_for_latest_account(
                    reference_snapshot, latest_snapshot
                )
        except ValueError as exc:
            return str(exc)
        return None

    @staticmethod
    def _non_replaceable_order_count(control: dict[str, object]) -> int:
        explicit = control.get("non_replaceable_open_order_count")
        if explicit is not None:
            return int(explicit)
        return int(
            control.get("open_order_count", control.get("unresolved_order_count", 0))
        )

    def _submit_ready_orders(self) -> dict[str, object]:
        """Push already-approved orders to the broker now.

        The background monitor would pick them up on its own within one poll
        interval; running it on demand removes the silent gap right after the
        user approves. Every guard still applies — this is non-strict, so a
        closed market or a paused order switch reports a skip rather than
        raising, and no order is submitted that the monitor would not submit.
        """
        settings = KisSettings.from_env(self.server.env_file)
        return submit_ready_orders(
            self.server.store, KisClient(settings), settings.environment
        )

    def _cancel_orders(self, order_ids: object) -> dict[str, object]:
        """Cancel in-flight orders on user request.

        `order_ids` may be omitted to cancel everything still in flight, or a
        list of ids to cancel a specific subset.
        """
        if order_ids is None:
            selected = None
        elif isinstance(order_ids, list) and order_ids:
            selected = []
            for order_id in order_ids:
                if isinstance(order_id, bool) or not isinstance(order_id, int):
                    raise ValueError("order_ids는 정수 목록이어야 합니다.")
                selected.append(order_id)
        else:
            raise ValueError("order_ids는 비어 있지 않은 정수 목록이어야 합니다.")
        settings = KisSettings.from_env(self.server.env_file)
        return cancel_active_orders(
            self.server.store,
            KisClient(settings),
            settings.environment,
            selected,
        )

    def _reconcile_orders(self) -> dict[str, object]:
        settings = KisSettings.from_env(self.server.env_file)
        if settings.environment != "paper":
            raise KisApiError(
                "모의투자 환경에서만 모의주문 체결을 동기화할 수 있습니다."
            )
        return reconcile_paper_orders(self.server.store, KisClient(settings))

    def _sync_account(self) -> dict[str, object]:
        settings = KisSettings.from_env(self.server.env_file)
        client = KisClient(settings)
        balance = collect_account_snapshot(client, settings.environment)
        self._enrich_snapshot_valuation(client, balance)
        snapshot_id = self.server.store.save_balance(balance, settings.environment)
        snapshot = self.server.store.latest()
        if not snapshot or snapshot["id"] != snapshot_id:
            raise KisApiError("저장한 계좌 스냅샷을 읽을 수 없습니다.")
        return snapshot

    def _enrich_snapshot_valuation(
        self, client: KisClient, balance: dict[str, Any]
    ) -> None:
        stored_context = self.server.store.latest_research_context()
        enrich_snapshot_valuation(
            client,
            balance,
            stored_context.get("content") if isinstance(stored_context, dict) else None,
        )

    def _risk_policy_payload(self) -> dict[str, object]:
        policy = RiskPolicy.from_toml(self.server.risk_policy)
        return {
            "path": str(self.server.risk_policy),
            "investment_appetite": self._investment_appetite(),
            "investment_appetite_options": [
                {"value": "stable", "label": "안정적"},
                {"value": "default", "label": "기본"},
                {"value": "aggressive", "label": "공격적"},
            ],
            "values": {
                key: getattr(policy, key)
                for key in EDITABLE_RISK_POLICY_FIELDS
            },
            "fixed_constraints": [
                {
                    "label": "제안 종목",
                    "value": "현재 보유 종목과 설정·내장 기본 후보군",
                },
                {"label": "주문 환경", "value": "KIS 모의투자만"},
                {"label": "주문 방식", "value": "지정가, 정수 수량"},
                {
                    "label": "주문 가능 시장",
                    "value": (
                        "KRX만. 해외 종목은 설정 파일에 적어도 거부하며, "
                        "해외 노출은 KRX 상장 해외 지수·채권 ETF로 담습니다"
                    ),
                },
                {
                    "label": "결제 통화",
                    "value": "원화 예수금. 환전하지 않습니다",
                },
                {
                    "label": "승인 계좌정보",
                    "value": f"{APPROVAL_SNAPSHOT_MAX_AGE_MINUTES}분 이내, 보유 종목 동일",
                },
                {"label": "제출 시간", "value": "국내 정규장 평일 09:00~15:30"},
                {
                    "label": "계획 교체",
                    "value": (
                        "KIS 미전송 대기 주문만 새 계획 승인 시 취소·대체, "
                        "전송·미확정 주문은 새 승인 차단"
                    ),
                },
                {"label": "승인 전 검사", "value": "제안과 주문 계획 리스크 검사 필수"},
                {"label": "AI 권한", "value": "리스크 정책 변경 불가"},
            ],
        }

    def _update_risk_policy(self, payload: dict[str, object]) -> dict[str, object]:
        values = payload.get("values", {})
        if not isinstance(values, dict):
            raise ValueError("저장할 리스크 설정값이 올바르지 않습니다.")
        investment_appetite = str(payload.get("investment_appetite") or self._investment_appetite())
        if investment_appetite not in INVESTMENT_APPETITE_PRESETS:
            raise ValueError("투자 성향 값이 올바르지 않습니다.")

        policy = RiskPolicy.from_toml(self.server.risk_policy)
        current = {
            key: getattr(policy, key)
            for key in EDITABLE_RISK_POLICY_FIELDS
        }
        if payload.get("investment_appetite"):
            current.update(INVESTMENT_APPETITE_PRESETS[investment_appetite])
        for key, value in values.items():
            if key not in EDITABLE_RISK_POLICY_FIELDS:
                raise ValueError(f"변경할 수 없는 리스크 설정입니다: {key}")
            value_type = EDITABLE_RISK_POLICY_FIELDS[key]
            if value_type == "boolean":
                if not isinstance(value, bool):
                    raise ValueError(f"{key} 값은 true 또는 false여야 합니다.")
                current[key] = value
            elif value_type == "integer":
                if isinstance(value, bool) or not isinstance(value, int):
                    raise ValueError(f"{key} 값은 정수여야 합니다.")
                current[key] = value
            else:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError(f"{key} 값은 숫자여야 합니다.")
                current[key] = float(value)

        updated = RiskPolicy(
            max_position_weight=current["max_position_weight"],
            max_country_weight=current["max_country_weight"],
            max_currency_weight=current["max_currency_weight"],
            min_cash_weight=current["min_cash_weight"],
            max_orders_per_trading_day=current["max_orders_per_trading_day"],
            max_daily_turnover=current["max_daily_turnover"],
            allow_market_orders=policy.allow_market_orders,
            require_fresh_quote=current["require_fresh_quote"],
            max_quote_age_minutes=current["max_quote_age_minutes"],
            require_source_attribution=current["require_source_attribution"],
            allow_ai_policy_changes=policy.allow_ai_policy_changes,
        )
        updated.validate()
        self._write_risk_policy(updated, investment_appetite)
        return self._risk_policy_payload()

    def _investment_appetite(self) -> str:
        try:
            data = tomllib.loads(self.server.risk_policy.read_text(encoding="utf-8"))
            value = str((data.get("automation") or {}).get("investment_appetite") or "default")
        except (FileNotFoundError, TypeError, tomllib.TOMLDecodeError):
            value = "default"
        return value if value in INVESTMENT_APPETITE_PRESETS else "default"

    def _write_risk_policy(self, policy: RiskPolicy, investment_appetite: str) -> None:
        path = self.server.risk_policy
        path.parent.mkdir(parents=True, exist_ok=True)
        data = "\n".join(
            [
                "version = 1",
                "",
                "[portfolio]",
                f"max_position_weight = {policy.max_position_weight:.4f}",
                f"max_country_weight = {policy.max_country_weight:.4f}",
                f"max_currency_weight = {policy.max_currency_weight:.4f}",
                f"min_cash_weight = {policy.min_cash_weight:.4f}",
                "",
                "[trading]",
                f"max_orders_per_trading_day = {policy.max_orders_per_trading_day}",
                f"max_daily_turnover = {policy.max_daily_turnover:.4f}",
                f"allow_market_orders = {str(policy.allow_market_orders).lower()}",
                f"require_fresh_quote = {str(policy.require_fresh_quote).lower()}",
                f"max_quote_age_minutes = {policy.max_quote_age_minutes}",
                "",
                "[automation]",
                'default_mode = "shadow"',
                f'investment_appetite = "{investment_appetite}"',
                f"require_source_attribution = {str(policy.require_source_attribution).lower()}",
                "require_risk_approval = true",
                f"allow_ai_policy_changes = {str(policy.allow_ai_policy_changes).lower()}",
                "",
            ]
        )
        temporary_path = path.with_suffix(f"{path.suffix}.tmp")
        temporary_path.write_text(data, encoding="utf-8")
        os.replace(temporary_path, path)

    def _build_order_draft_for_analysis(
        self, analysis_id: int
    ) -> tuple[
        dict[str, object],
        dict[str, object],
        dict[str, object],
        dict[str, object],
        dict[str, object],
    ]:
        analysis = self.server.store.latest_analysis()
        if not analysis or analysis["id"] != analysis_id:
            raise ValueError("최신 AI 분석만 승인할 수 있습니다.")
        proposal = analysis["result"].get("proposal")
        if not isinstance(proposal, dict) or proposal.get("status") != "proposed":
            raise ValueError("승인할 목표 포트폴리오 제안이 없습니다.")

        snapshot = self.server.store.get_snapshot(analysis["snapshot_id"])
        latest_snapshot = self.server.store.latest()

        risk = self.server.store.latest_risk_evaluation()
        plan = risk.get("plan", {}) if risk else {}
        if (
            not risk
            or not risk["passed"]
            or plan.get("evaluation_scope") != "proposal"
            or plan.get("analysis_id") != analysis_id
            or plan.get("snapshot_id") != analysis["snapshot_id"]
        ):
            raise ValueError("이 제안과 일치하는 통과된 리스크 검사가 필요합니다.")
        snapshot = self._planning_snapshot_for_latest_account(
            snapshot, latest_snapshot
        )
        if snapshot["id"] != analysis["snapshot_id"]:
            self._refresh_reused_proposal_market_data(snapshot, proposal)
            plan = {
                **build_proposal_risk_plan(snapshot, proposal),
                "analysis_id": analysis_id,
                "snapshot_id": snapshot["id"],
            }
        draft = build_order_draft(
            snapshot,
            {"analysis_id": analysis_id, "proposal": proposal},
        )
        return draft, snapshot, plan, risk, proposal

    def _refresh_reused_proposal_market_data(
        self,
        snapshot: dict[str, object],
        proposal: dict[str, object],
    ) -> None:
        symbols = {
            str(allocation.get("symbol") or "")
            for allocation in proposal.get("allocations") or []
        }
        symbols.update(
            str(position.get("pdno") or "")
            for position in snapshot.get("positions") or []
            if float(position.get("hldg_qty") or 0) != 0
        )
        selected = [
            position
            for position in snapshot.get("positions") or []
            if str(position.get("pdno") or "") in symbols
        ]
        if not selected:
            return
        settings = KisSettings.from_env(self.server.env_file)
        # Refreshing a quote replaces market_data wholesale; the daily trend the
        # planning run collected is still valid and must survive it.
        previous = [position.get("market_data") for position in selected]
        add_market_context(KisClient(settings), selected)
        for earlier, position in zip(previous, selected):
            carry_price_trend(earlier, position.get("market_data"))
        stored_context = self.server.store.latest_research_context()
        add_fx_valuation(
            selected,
            stored_context["content"] if stored_context else None,
            snapshot.get("overseas_currencies") or [],
        )

    @staticmethod
    def _planning_snapshot_for_latest_account(
        reference: dict[str, object] | None,
        latest: dict[str, object] | None,
    ) -> dict[str, object]:
        if not reference or not latest:
            raise ValueError("계좌 스냅샷을 확인할 수 없습니다.")
        DashboardHandler._ensure_snapshot_recent(reference)
        DashboardHandler._ensure_snapshot_recent(latest)
        if (
            reference.get("id") == latest.get("id")
            and DashboardHandler._account_state_signature(reference)
            == DashboardHandler._account_state_signature(latest)
        ):
            return reference
        if (
            reference.get("environment") != latest.get("environment")
            or DashboardHandler._holdings_signature(reference)
            != DashboardHandler._holdings_signature(latest)
        ):
            raise ValueError(
                "제안 생성 이후 보유 종목이 변경되었습니다. 새 분석이 필요합니다."
            )
        return {**reference, **latest, "positions": reference.get("positions") or []}

    def _preview_order_plan(self, analysis_id: int) -> dict[str, object]:
        draft, snapshot, proposal_plan, _, _ = self._build_order_draft_for_analysis(
            analysis_id
        )
        blockers = list(draft.get("blockers") or [])
        if blockers:
            violations = [
                {"code": "order_plan_blocked", "message": str(message)}
                for message in blockers
            ]
        else:
            risk_plan = build_order_risk_plan(
                proposal_plan,
                {"id": None, "approval_id": None, "plan": draft},
                snapshot.get("total_evaluation_amount"),
                self.server.store.trading_activity_metrics(),
            )
            policy = RiskPolicy.from_toml(self.server.risk_policy)
            violations = [
                {"code": item.code, "message": item.message}
                for item in RiskEngine(policy).evaluate(risk_plan)
            ]
            blockers.extend(item["message"] for item in violations)
        status = "BLOCKED" if blockers else "DRAFT"
        return {
            "id": None,
            "approval_id": None,
            "snapshot_id": snapshot["id"],
            "created_at": None,
            "status": status,
            "plan": {**draft, "blockers": blockers},
            "preview": True,
            "risk": {"passed": not violations, "violations": violations},
        }

    def _approve_latest_proposal(self, analysis_id: int) -> dict[str, object]:
        draft, snapshot, plan, risk, proposal = self._build_order_draft_for_analysis(
            analysis_id
        )
        approval = self.server.store.approve_proposal(
            analysis_id, risk["id"], snapshot["id"], proposal
        )
        draft["approval_id"] = approval["id"]
        order_plan = self.server.store.save_order_plan(
            approval["id"], snapshot["id"], draft
        )
        self._save_order_plan_risk(order_plan, plan, snapshot)
        return approval

    def _save_order_plan_risk(
        self,
        order_plan: dict[str, object],
        proposal_plan: dict[str, object],
        snapshot: dict[str, object],
    ) -> int:
        policy = RiskPolicy.from_toml(self.server.risk_policy)
        plan_data = order_plan.get("plan", {})
        blockers = plan_data.get("blockers", []) if isinstance(plan_data, dict) else []
        if order_plan.get("status") == "BLOCKED":
            risk_plan = {
                **proposal_plan,
                "evaluation_scope": "order_plan",
                "order_plan_id": order_plan.get("id"),
                "approval_id": order_plan.get("approval_id"),
            }
            violations = [
                {"code": "order_plan_blocked", "message": str(message)}
                for message in blockers
            ]
        else:
            risk_plan = build_order_risk_plan(
                proposal_plan,
                order_plan,
                snapshot.get("total_evaluation_amount"),
                self.server.store.trading_activity_metrics(),
            )
            violations = [
                {"code": item.code, "message": item.message}
                for item in RiskEngine(policy).evaluate(risk_plan)
            ]
        policy_hash = hashlib.sha256(self.server.risk_policy.read_bytes()).hexdigest()
        return self.server.store.save_risk_evaluation(
            policy_hash, risk_plan, violations
        )

    def _approve_order_execution(self, order_plan_id: int) -> dict[str, object]:
        control = self.server.store.order_submission_control()
        if not control["orders_enabled"]:
            raise ValueError("신규 주문이 중지되어 실행 승인할 수 없습니다.")
        if self._non_replaceable_order_count(control) > 0:
            raise ValueError(
                "이미 KIS에 전송된 주문 또는 미확정 주문을 먼저 취소·확인해야 "
                "실행 승인할 수 있습니다."
            )
        order_plan = self.server.store.latest_order_plan()
        if not order_plan or order_plan["id"] != order_plan_id:
            raise ValueError("최신 주문 계획만 실행 승인할 수 있습니다.")
        if order_plan["status"] != "DRAFT":
            raise ValueError("차단된 주문 계획은 실행 승인할 수 없습니다.")

        snapshot = self.server.store.get_snapshot(order_plan["snapshot_id"])
        latest_snapshot = self.server.store.latest()
        self._ensure_account_state_current(snapshot, latest_snapshot, "주문 계획")
        approval = self.server.store.get_approval(order_plan["approval_id"])
        if not approval:
            raise ValueError("주문 계획에 연결된 목표 포트폴리오를 찾을 수 없습니다.")
        recalculated = build_order_draft(snapshot, approval)
        if recalculated["status"] != "DRAFT":
            blockers = " · ".join(recalculated.get("blockers") or [])
            raise ValueError(
                "목표 포트폴리오를 수량 주문으로 실행할 수 없습니다. "
                + (blockers or "새 목표 포트폴리오가 필요합니다.")
            )
        stored_orders = order_plan.get("plan", {}).get("orders") or []
        if self._order_quantity_signature(
            recalculated.get("orders") or []
        ) != self._order_quantity_signature(stored_orders):
            raise ValueError(
                "목표 포트폴리오와 저장된 주문 준비안이 일치하지 않습니다. "
                "새 계획을 생성해 주세요."
            )
        if not self._stored_price_ranges_match_proposal(stored_orders, approval):
            raise ValueError(
                "저장된 주문의 AI 허용 가격 범위가 목표 포트폴리오와 일치하지 않습니다. "
                "새 계획을 생성해 주세요."
            )

        risk = self.server.store.latest_risk_evaluation()
        risk_plan = risk.get("plan", {}) if risk else {}
        if (
            not risk
            or not risk["passed"]
            or risk_plan.get("evaluation_scope") != "order_plan"
            or risk_plan.get("order_plan_id") != order_plan_id
        ):
            raise ValueError("이 주문 계획과 일치하는 통과된 전체 리스크 검사가 필요합니다.")
        return self.server.store.approve_execution(
            order_plan_id, risk["id"], stored_orders
        )

    @staticmethod
    def _order_quantity_signature(
        orders: list[dict[str, object]],
    ) -> tuple[tuple[object, ...], ...]:
        return tuple(sorted(
            (
                order.get("symbol"),
                order.get("market"),
                order.get("currency"),
                order.get("side"),
                order.get("quantity"),
                order.get("current_quantity"),
                order.get("target_quantity"),
            )
            for order in orders
        ))

    @staticmethod
    def _stored_price_ranges_match_proposal(
        orders: list[dict[str, object]],
        approval: dict[str, object],
    ) -> bool:
        allocations = {
            str(item.get("symbol") or ""): item
            for item in (approval.get("proposal") or {}).get("allocations") or []
        }
        try:
            for order in orders:
                allocation = allocations.get(str(order.get("symbol") or ""))
                if not allocation:
                    return False
                reference = Decimal(str(order.get("reference_price")))
                minimum = Decimal(str(order.get("minimum_price")))
                maximum = Decimal(str(order.get("maximum_price")))
                limit = Decimal(str(order.get("limit_price")))
                order_rate = Decimal(str(order.get("max_price_deviation_rate")))
                proposal_rate = Decimal(
                    str(allocation.get("max_price_deviation_rate"))
                )
                if (
                    not reference.is_finite()
                    or reference <= 0
                    or order_rate != proposal_rate
                    or limit != reference
                    or minimum != reference * (Decimal("1") - proposal_rate)
                    or maximum != reference * (Decimal("1") + proposal_rate)
                ):
                    return False
        except (InvalidOperation, TypeError, ValueError):
            return False
        return True

    @staticmethod
    def _ensure_account_state_current(
        reference: dict[str, object] | None,
        latest: dict[str, object] | None,
        subject: str,
    ) -> None:
        """Whether stored order quantities may still be approved as they are.

        The strict rule, for resuming an approval that stopped half way: those
        quantities were sized from this snapshot's 평가금액, so a moved
        valuation really does invalidate them. A first approval is different -
        it rebuilds the draft against the newer snapshot - and asks
        `_planning_snapshot_for_latest_account` instead.

        Both refusals used to arrive as "계좌 구성이 변경되었습니다", which named
        the one thing that had not changed.
        """
        if not reference or not latest:
            raise ValueError("계좌 스냅샷을 확인할 수 없습니다.")
        now = datetime.now(timezone.utc)
        for snapshot in (reference, latest):
            captured_at = datetime.fromisoformat(str(snapshot["captured_at"])).astimezone(
                timezone.utc
            )
            if now - captured_at > timedelta(minutes=APPROVAL_SNAPSHOT_MAX_AGE_MINUTES):
                raise ValueError(
                    "계좌 정보가 오래되어 안전하게 승인할 수 없어요. "
                    "최신 잔고를 확인한 뒤 새 주문 계획을 만들어 주세요."
                )
        if (
            reference.get("environment") != latest.get("environment")
            or DashboardHandler._holdings_signature(reference)
            != DashboardHandler._holdings_signature(latest)
        ):
            raise ValueError(
                f"{subject} 생성 이후 보유 종목이 변경되었습니다. 새 분석이 필요합니다."
            )
        if DashboardHandler._account_state_signature(
            reference
        ) != DashboardHandler._account_state_signature(latest):
            raise ValueError(
                f"{subject} 생성 이후 계좌 평가금액이 달라졌습니다. "
                "저장된 수량은 그때의 평가금액으로 계산한 것이라 "
                "새 계획을 생성해야 합니다."
            )

    @staticmethod
    def _ensure_snapshot_recent(snapshot: dict[str, object]) -> None:
        if not DashboardHandler._snapshot_is_recent(snapshot):
            raise ValueError(
                "이 계획의 계좌 기준 시간이 만료됐습니다. "
                "이 계획은 다시 승인할 수 없으므로 새 주문 계획을 만들어 주세요."
            )

    @staticmethod
    def _snapshot_is_recent(snapshot: dict[str, object] | None) -> bool:
        if not snapshot:
            return False
        try:
            captured_at = datetime.fromisoformat(
                str(snapshot["captured_at"])
            ).astimezone(timezone.utc)
        except (KeyError, TypeError, ValueError):
            return False
        return datetime.now(timezone.utc) - captured_at <= timedelta(
            minutes=APPROVAL_SNAPSHOT_MAX_AGE_MINUTES
        )

    @staticmethod
    def _holdings_signature(snapshot: dict[str, object]) -> tuple[object, ...]:
        holdings = []
        for position in snapshot.get("positions") or []:
            try:
                quantity = Decimal(str(position.get("hldg_qty") or "0"))
            except (InvalidOperation, ValueError):
                quantity = Decimal("0")
            if quantity == 0:
                continue
            holdings.append(
                (
                    str(position.get("pdno") or ""),
                    str(position.get("market") or ""),
                    str(position.get("currency") or ""),
                    quantity,
                )
            )
        return tuple(sorted(holdings))

    @staticmethod
    def _account_state_signature(snapshot: dict[str, object]) -> tuple[object, ...]:
        def amount(key: str) -> Decimal:
            try:
                return Decimal(str(snapshot.get(key) or "0"))
            except (InvalidOperation, ValueError):
                return Decimal("0")

        return (
            snapshot.get("environment"),
            amount("domestic_evaluation_amount"),
            amount("overseas_evaluation_amount"),
            DashboardHandler._holdings_signature(snapshot),
        )

    def _send_json(self, payload: object, *, status: int = 200) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(data, "application/json; charset=utf-8", status=status)

    def _send_bytes(
        self,
        data: bytes,
        content_type: str,
        *,
        status: int = 200,
        cache_control: str = "no-store",
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        # Account and order payloads stay uncached by default; only the static
        # assets opt into a lifetime, and only when their URL is fingerprinted.
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        return


def create_dashboard_server(
    database: Path,
    host: str = "127.0.0.1",
    port: int = 8000,
    risk_policy: Path = Path("config/risk-policy.toml"),
    env_file: Path = Path(".env"),
    *,
    shadow_runner: Callable[[str, Event], None],
) -> DashboardServer:
    store = SnapshotStore(database)
    store.initialize()
    return DashboardServer(
        (host, port), store, risk_policy, env_file, shadow_runner
    )
