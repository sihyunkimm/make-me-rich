from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from make_me_rich.execution import build_order_draft
from make_me_rich.storage import SnapshotStore
from make_me_rich.scheduler import schedule_status


WEB_ROOT = Path(__file__).parent / "web"


class DashboardServer(ThreadingHTTPServer):
    def __init__(
        self,
        address: tuple[str, int],
        store: SnapshotStore,
        schedule_config: Path,
    ) -> None:
        super().__init__(address, DashboardHandler)
        self.store = store
        self.schedule_config = schedule_config


class DashboardHandler(BaseHTTPRequestHandler):
    server: DashboardServer

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/health":
            self._send_json(self.server.store.health())
            return
        if parsed.path == "/api/schedule":
            status = schedule_status(self.server.schedule_config)
            status["runtime"] = self.server.store.scheduler_status()
            self._send_json(status)
            return
        if parsed.path == "/api/risk/latest":
            self._send_json(self.server.store.latest_risk_evaluation())
            return
        if parsed.path == "/api/approvals/latest":
            self._send_json(self.server.store.latest_approval())
            return
        if parsed.path == "/api/order-plans/latest":
            self._send_json(self.server.store.latest_order_plan())
            return
        if parsed.path == "/api/research/latest":
            self._send_json(self.server.store.latest_research_context())
            return
        if parsed.path == "/api/operations/latest":
            self._send_json(self.server.store.latest_operation())
            return
        if parsed.path == "/api/operations":
            query = parse_qs(parsed.query)
            try:
                limit = int(query.get("limit", ["20"])[0])
            except ValueError:
                limit = 20
            self._send_json(self.server.store.operation_history(limit))
            return
        if parsed.path == "/api/snapshots/latest":
            self._send_json(self.server.store.latest())
            return
        if parsed.path == "/api/snapshots":
            values = parse_qs(parsed.query).get("limit", ["20"])
            try:
                limit = int(values[0])
            except ValueError:
                limit = 20
            self._send_json(self.server.store.history(limit))
            return
        if parsed.path == "/api/analyses/latest":
            self._send_json(self.server.store.latest_analysis())
            return
        if parsed.path == "/api/analyses":
            query = parse_qs(parsed.query)
            try:
                limit = int(query.get("limit", ["20"])[0])
            except ValueError:
                limit = 20
            self._send_json(self.server.store.analysis_history(limit))
            return
        if parsed.path == "/api/audit":
            query = parse_qs(parsed.query)
            try:
                limit = int(query.get("limit", ["50"])[0])
            except ValueError:
                limit = 50
            self._send_json(self.server.store.audit_history(limit))
            return
        static_files = {
            "/": ("index.html", "text/html; charset=utf-8"),
            "/app.js": ("app.js", "text/javascript; charset=utf-8"),
            "/styles.css": ("styles.css", "text/css; charset=utf-8"),
        }
        static_file = static_files.get(parsed.path)
        if static_file:
            filename, content_type = static_file
            self._send_bytes((WEB_ROOT / filename).read_bytes(), content_type)
            return
        self.send_error(404)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/api/approvals":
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
            analysis_id = payload.get("analysis_id")
            if isinstance(analysis_id, bool) or not isinstance(analysis_id, int):
                raise ValueError("analysis_id가 필요합니다.")
            approval = self._approve_latest_proposal(analysis_id)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            self._send_json({"error": str(exc)}, status=400)
            return
        self._send_json(approval, status=201)

    def _approve_latest_proposal(self, analysis_id: int) -> dict[str, object]:
        analysis = self.server.store.latest_analysis()
        if not analysis or analysis["id"] != analysis_id:
            raise ValueError("최신 AI 분석만 승인할 수 있습니다.")
        proposal = analysis["result"].get("proposal")
        if not isinstance(proposal, dict) or proposal.get("status") != "proposed":
            raise ValueError("승인할 목표 포트폴리오 제안이 없습니다.")

        snapshot = self.server.store.latest()
        if not snapshot or snapshot["id"] != analysis["snapshot_id"]:
            raise ValueError("최신 계좌 스냅샷에 대한 제안만 승인할 수 있습니다.")
        captured_at = datetime.fromisoformat(snapshot["captured_at"]).astimezone(timezone.utc)
        if datetime.now(timezone.utc) - captured_at > timedelta(minutes=30):
            raise ValueError("계좌 스냅샷이 30분보다 오래되어 승인할 수 없습니다.")

        risk = self.server.store.latest_risk_evaluation()
        plan = risk.get("plan", {}) if risk else {}
        if (
            not risk
            or not risk["passed"]
            or plan.get("evaluation_scope") != "proposal"
            or plan.get("analysis_id") != analysis_id
            or plan.get("snapshot_id") != snapshot["id"]
        ):
            raise ValueError("이 제안과 일치하는 통과된 리스크 검사가 필요합니다.")
        draft = build_order_draft(
            snapshot,
            {"analysis_id": analysis_id, "proposal": proposal},
        )
        approval = self.server.store.approve_proposal(
            analysis_id, risk["id"], snapshot["id"], proposal
        )
        draft["approval_id"] = approval["id"]
        self.server.store.save_order_plan(approval["id"], snapshot["id"], draft)
        return approval

    def _send_json(self, payload: object, *, status: int = 200) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(data, "application/json; charset=utf-8", status=status)

    def _send_bytes(self, data: bytes, content_type: str, *, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        return


def serve_dashboard(
    database: Path,
    host: str = "127.0.0.1",
    port: int = 8000,
    schedule_config: Path = Path("config/schedule.toml"),
) -> None:
    store = SnapshotStore(database)
    store.initialize()
    server = DashboardServer((host, port), store, schedule_config)
    print(f"관리 페이지: http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
