import os
import unittest
from pathlib import Path
from unittest.mock import patch

from make_me_rich.config import ConfigError, KisSettings


class KisSettingsTests(unittest.TestCase):
    def test_paper_environment_uses_virtual_domain_and_tr_id(self):
        settings = KisSettings("paper", "key", "secret", "12345678")

        settings.validate()

        self.assertIn("openapivts", settings.base_url)
        self.assertEqual("VTTC8434R", settings.balance_tr_id)
        self.assertEqual("VTTS3012R", settings.overseas_balance_tr_id)

    def test_missing_credentials_are_rejected(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ConfigError, "KIS_APP_KEY"):
                KisSettings.from_env(Path("missing-test.env"))

    def test_account_number_must_be_eight_digits(self):
        settings = KisSettings("paper", "key", "secret", "123")

        with self.assertRaisesRegex(ConfigError, "앞 8자리"):
            settings.validate()


if __name__ == "__main__":
    unittest.main()
