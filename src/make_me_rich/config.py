from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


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
class OpenAISettings:
    api_key: str
    model: str = "gpt-5.4-mini"

    @classmethod
    def from_env(cls, dotenv_path: Path | None = None) -> "OpenAISettings":
        load_dotenv(dotenv_path or Path(".env"))
        settings = cls(
            api_key=os.getenv("OPENAI_API_KEY", "").strip(),
            model=os.getenv("OPENAI_MODEL", "gpt-5.4-mini").strip(),
        )
        if not settings.api_key:
            raise ConfigError("필수 환경변수가 없습니다: OPENAI_API_KEY")
        if not settings.model:
            raise ConfigError("OPENAI_MODEL은 비워둘 수 없습니다.")
        return settings
