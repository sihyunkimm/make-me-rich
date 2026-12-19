from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse


class ConfigError(ValueError):
    pass


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return

    for line_number, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ConfigError(f"{path}:{line_number}: KEY=VALUE 형식이 아닙니다.")
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        os.environ.setdefault(key, value)


@dataclass(frozen=True)
class KisSettings:
    environment: str
    app_key: str
    app_secret: str
    account_number: str
    account_product_code: str = "01"

    @property
    def base_url(self) -> str:
        if self.environment == "paper":
            return "https://openapivts.koreainvestment.com:29443"
        return "https://openapi.koreainvestment.com:9443"

    @property
    def balance_tr_id(self) -> str:
        return "VTTC8434R" if self.environment == "paper" else "TTTC8434R"

    @property
    def overseas_balance_tr_id(self) -> str:
        return "VTTS3012R" if self.environment == "paper" else "TTTS3012R"

    @classmethod
    def from_env(cls, dotenv_path: Path | None = None) -> "KisSettings":
        load_dotenv(dotenv_path or Path(".env"))
        settings = cls(
            environment=os.getenv("KIS_ENV", "paper").strip().lower(),
            app_key=os.getenv("KIS_APP_KEY", "").strip(),
            app_secret=os.getenv("KIS_APP_SECRET", "").strip(),
            account_number=os.getenv("KIS_ACCOUNT_NUMBER", "").replace("-", "").strip(),
            account_product_code=os.getenv("KIS_ACCOUNT_PRODUCT_CODE", "01").strip(),
        )
        settings.validate()
        return settings

    def validate(self) -> None:
        if self.environment not in {"paper", "live"}:
            raise ConfigError("KIS_ENV는 paper 또는 live여야 합니다.")
        missing = [
            name
            for name, value in (
                ("KIS_APP_KEY", self.app_key),
                ("KIS_APP_SECRET", self.app_secret),
                ("KIS_ACCOUNT_NUMBER", self.account_number),
            )
            if not value
        ]
        if missing:
            raise ConfigError(f"필수 환경변수가 없습니다: {', '.join(missing)}")
        if not (self.account_number.isdigit() and len(self.account_number) == 8):
            raise ConfigError("KIS_ACCOUNT_NUMBER에는 계좌번호 앞 8자리만 입력하세요.")
        if not (self.account_product_code.isdigit() and len(self.account_product_code) == 2):
            raise ConfigError("KIS_ACCOUNT_PRODUCT_CODE는 계좌번호 뒤 2자리여야 합니다.")


@dataclass(frozen=True)
class OllamaSettings:
    base_url: str = "http://127.0.0.1:11434"
    model: str = "qwen3:8b"
    #: A qwen3:8b analysis of this account measured 123-129 seconds with the
    #: model already resident. At 180 the margin was thin enough that one slow
    #: run timed out, and a timeout costs two attempts before it gives up —
    #: more waiting than simply allowing the slow run to finish.
    timeout_seconds: int = 300
    context_length: int = 16384
    output_tokens: int = 4096

    @classmethod
    def from_env(cls, dotenv_path: Path | None = None) -> "OllamaSettings":
        load_dotenv(dotenv_path or Path(".env"))
        try:
            settings = cls(
                base_url=os.getenv(
                    "OLLAMA_BASE_URL", "http://127.0.0.1:11434"
                ).strip().rstrip("/"),
                model=os.getenv("OLLAMA_MODEL", "qwen3:8b").strip(),
                timeout_seconds=int(os.getenv("OLLAMA_TIMEOUT_SECONDS", "300")),
                context_length=int(os.getenv("OLLAMA_CONTEXT_LENGTH", "16384")),
                output_tokens=int(os.getenv("OLLAMA_OUTPUT_TOKENS", "4096")),
            )
        except ValueError as exc:
            raise ConfigError("Ollama 숫자 설정이 올바르지 않습니다.") from exc
        settings.validate()
        return settings

    def validate(self) -> None:
        parsed = urlparse(self.base_url)
        if parsed.scheme != "http" or parsed.hostname not in {
            "127.0.0.1",
            "localhost",
            "::1",
        }:
            raise ConfigError("OLLAMA_BASE_URL은 로컬 HTTP 주소만 사용할 수 있습니다.")
        if not self.model:
            raise ConfigError("OLLAMA_MODEL은 비워둘 수 없습니다.")
        if self.timeout_seconds < 1:
            raise ConfigError("OLLAMA_TIMEOUT_SECONDS는 1 이상이어야 합니다.")
        if self.context_length < 2048:
            raise ConfigError("OLLAMA_CONTEXT_LENGTH는 2048 이상이어야 합니다.")
        if self.output_tokens < 256:
            raise ConfigError("OLLAMA_OUTPUT_TOKENS는 256 이상이어야 합니다.")
