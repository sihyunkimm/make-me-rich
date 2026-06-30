import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from make_me_rich.config import KisSettings
from make_me_rich.kis import KisApiError, KisClient, KisResponse


class KisClientTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        settings = KisSettings("paper", "key", "secret", "12345678")
        self.client = KisClient(settings, Path(self.temporary_directory.name))

    def test_token_is_cached_and_reused(self):
        self.client._request_json = Mock(
            return_value=KisResponse({"access_token": "token", "expires_in": 3600}, {})
        )

        first = self.client.get_access_token()
        second = self.client.get_access_token()

        self.assertEqual("token", first)
        self.assertEqual("token", second)
        self.client._request_json.assert_called_once()

    def test_balance_uses_paper_tr_id(self):
        self.client.get_access_token = Mock(return_value="token")
        self.client._request_json = Mock(
            return_value=KisResponse(
                {"rt_cd": "0", "output1": [{"pdno": "005930"}], "output2": []},
                {"tr_cont": ""},
            )
        )

        result = self.client.get_domestic_balance()

        self.assertEqual("005930", result["positions"][0]["pdno"])
        self.assertEqual("VTTC8434R", self.client._request_json.call_args.kwargs["headers"]["tr_id"])

    def test_api_error_is_raised(self):
        with self.assertRaisesRegex(KisApiError, "EGW00123"):
            self.client._ensure_success({"rt_cd": "1", "msg_cd": "EGW00123", "msg1": "실패"})


if __name__ == "__main__":
    unittest.main()
