import unittest
from unittest.mock import Mock

from make_me_rich.kis import KisApiError
from make_me_rich.order_submission import submit_ready_orders


class OrderSubmissionTests(unittest.TestCase):
    def test_live_environment_never_reaches_order_submission(self):
        store = Mock()
        client = Mock()

        result = submit_ready_orders(store, client, "live")

        self.assertEqual([], result["submitted_orders"])
        self.assertIn("실계좌 주문은 지원하지 않아", result["skipped_reason"])
        self.assertEqual([], store.method_calls)
        self.assertEqual([], client.method_calls)

    def test_strict_live_submission_is_rejected(self):
        with self.assertRaisesRegex(KisApiError, "실계좌 주문은 지원하지 않아"):
            submit_ready_orders(Mock(), Mock(), "live", strict=True)


if __name__ == "__main__":
    unittest.main()
