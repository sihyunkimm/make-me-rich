import os
import unittest
from pathlib import Path
from unittest.mock import patch

from make_me_rich.config import ConfigError, KisSettings, OllamaSettings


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


class OllamaSettingsTests(unittest.TestCase):
    def test_defaults_use_local_qwen_model(self):
        with patch.dict(os.environ, {}, clear=True):
            settings = OllamaSettings.from_env(Path("missing-test.env"))

        self.assertEqual("http://127.0.0.1:11434", settings.base_url)
        self.assertEqual("qwen3:8b", settings.model)
        self.assertEqual(300, settings.timeout_seconds)
        self.assertEqual(16384, settings.context_length)
        self.assertEqual(4096, settings.output_tokens)

    def test_remote_ollama_url_is_rejected(self):
        with patch.dict(
            os.environ,
            {"OLLAMA_BASE_URL": "https://ollama.example.com"},
            clear=True,
        ):
            with self.assertRaisesRegex(ConfigError, "로컬 HTTP"):
                OllamaSettings.from_env(Path("missing-test.env"))

    def test_ollama_context_and_output_tokens_can_be_overridden(self):
        with patch.dict(
            os.environ,
            {
                "OLLAMA_CONTEXT_LENGTH": "32768",
                "OLLAMA_OUTPUT_TOKENS": "4096",
            },
            clear=True,
        ):
            settings = OllamaSettings.from_env(Path("missing-test.env"))

        self.assertEqual(32768, settings.context_length)
        self.assertEqual(4096, settings.output_tokens)


if __name__ == "__main__":
    unittest.main()
