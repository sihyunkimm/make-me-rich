import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from make_me_rich.dashboard import DashboardHandler


class DashboardHandlerTests(unittest.TestCase):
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

    @patch("make_me_rich.dashboard.schedule_status")
    def test_schedule_route_uses_server_config(self, status):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.path = "/api/schedule"
        handler.server = Mock()
        handler.server.schedule_config = Path("config/schedule.toml")
        handler.server.store.scheduler_status.return_value = {"status": "running"}
        handler._send_json = Mock()
        status.return_value = {"configured": True}

        handler.do_GET()

        status.assert_called_once_with(Path("config/schedule.toml"))
        handler.server.store.scheduler_status.assert_called_once_with()
        handler._send_json.assert_called_once_with(
            {"configured": True, "runtime": {"status": "running"}}
        )


if __name__ == "__main__":
    unittest.main()
