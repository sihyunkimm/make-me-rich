from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


class AutomationPolicyError(ValueError):
    pass


MODEL_PROVIDER_POLICIES = {
    "ollama": {
        "automatic_orders_allowed": True,
        "message": "로컬 모델 정책은 사용자가 확인합니다.",
    },
    "openai": {
        "automatic_orders_allowed": False,
        "message": "OpenAI 정책상 자동 금융 의사결정·주문은 사용할 수 없습니다.",
    },
}


@dataclass(frozen=True)
class AutomationSettings:
    enabled: bool = False
    interval_value: int | None = None
    interval_unit: str = "hours"
    model_provider: str = "ollama"
    configured_at: datetime | None = None

    @classmethod
    def from_toml(cls, path: Path) -> "AutomationSettings":
        if not path.exists():
            return cls()
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            raise AutomationPolicyError("자동 운용 설정 파일을 읽을 수 없습니다.") from exc
        values = data.get("automation")
        if not isinstance(values, dict):
            return cls()
        configured_at = values.get("configured_at")
        try:
            parsed_at = (
                datetime.fromisoformat(str(configured_at)).astimezone(timezone.utc)
                if configured_at
                else None
            )
        except ValueError as exc:
            raise AutomationPolicyError("자동 운용 설정 시각이 올바르지 않습니다.") from exc
        settings = cls(
            enabled=bool(values.get("enabled", False)),
            interval_value=values.get("interval_value"),
            interval_unit=str(values.get("interval_unit") or "hours"),
            model_provider=str(values.get("model_provider") or "ollama"),
            configured_at=parsed_at,
        )
        settings.validate()
        return settings

    @property
    def policy(self) -> dict[str, Any]:
        return MODEL_PROVIDER_POLICIES.get(
            self.model_provider,
            {
                "automatic_orders_allowed": False,
                "message": "알 수 없는 모델 공급자는 자동 주문을 허용하지 않습니다.",
            },
        )

    @property
    def interval(self) -> timedelta | None:
        if self.interval_value is None:
            return None
        return timedelta(**{self.interval_unit: self.interval_value})

    def validate(self) -> None:
        if self.interval_unit not in {"hours", "days"}:
            raise AutomationPolicyError("자동 운용 주기는 시간 또는 일 단위여야 합니다.")
        if self.interval_value is not None and (
            isinstance(self.interval_value, bool)
            or not isinstance(self.interval_value, int)
            or self.interval_value < 1
            or self.interval_value > 365
        ):
            raise AutomationPolicyError("자동 운용 주기는 1부터 365 사이의 정수여야 합니다.")
        if self.enabled:
            if self.interval_value is None:
                raise AutomationPolicyError("자동 운용 주기를 입력해 주세요.")
            if not self.policy["automatic_orders_allowed"]:
                raise AutomationPolicyError(str(self.policy["message"]))

    def next_run_at(
        self, last_run_at: datetime | None, now: datetime | None = None
    ) -> datetime | None:
        if not self.enabled or not self.interval:
            return None
        baseline = last_run_at or self.configured_at or now or datetime.now(timezone.utc)
        return baseline.astimezone(timezone.utc) + self.interval

    def is_due(self, last_run_at: datetime | None, now: datetime | None = None) -> bool:
        next_run = self.next_run_at(last_run_at, now)
        return bool(next_run and (now or datetime.now(timezone.utc)) >= next_run)


def write_automation_settings(path: Path, settings: AutomationSettings) -> AutomationSettings:
    configured = AutomationSettings(
        enabled=settings.enabled,
        interval_value=settings.interval_value,
        interval_unit=settings.interval_unit,
        model_provider=settings.model_provider,
        configured_at=datetime.now(timezone.utc),
    )
    configured.validate()
    path.parent.mkdir(parents=True, exist_ok=True)
    value = "" if configured.interval_value is None else str(configured.interval_value)
    content = "\n".join(
        [
            "[automation]",
            f"enabled = {str(configured.enabled).lower()}",
            f"interval_value = {value}" if value else "# interval_value is required when enabled",
            f'interval_unit = "{configured.interval_unit}"',
            f'model_provider = "{configured.model_provider}"',
            f'configured_at = "{configured.configured_at.isoformat()}"',
            "",
        ]
    )
    temporary = path.with_suffix(f"{path.suffix}.tmp")
    temporary.write_text(content, encoding="utf-8")
    os.replace(temporary, path)
    return configured
