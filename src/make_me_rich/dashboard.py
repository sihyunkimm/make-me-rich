from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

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

    def _send_json(self, payload: object) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(data, "application/json; charset=utf-8")

    def _send_bytes(self, data: bytes, content_type: str) -> None:
        self.send_response(200)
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
