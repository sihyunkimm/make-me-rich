from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlparse


class ResearchContextError(ValueError):
    pass


ALLOWED_CATEGORIES = {"market", "news", "fx", "consensus"}


def validate_research_context(context: Any) -> dict[str, Any]:
    if not isinstance(context, dict):
        raise ResearchContextError("연구 컨텍스트는 JSON 객체여야 합니다.")
    _aware_datetime(context.get("captured_at"), "captured_at")
    items = context.get("items")
    if not isinstance(items, list) or not items:
        raise ResearchContextError("연구 컨텍스트 items는 비어 있지 않은 배열이어야 합니다.")

    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise ResearchContextError(f"items[{index}]는 객체여야 합니다.")
        if item.get("category") not in ALLOWED_CATEGORIES:
            raise ResearchContextError(f"items[{index}].category 값이 올바르지 않습니다.")
        for field in ("title", "summary"):
            if not isinstance(item.get(field), str) or not item[field].strip():
                raise ResearchContextError(f"items[{index}].{field} 값이 필요합니다.")
        symbols = item.get("symbols")
        if not isinstance(symbols, list) or any(not isinstance(symbol, str) for symbol in symbols):
            raise ResearchContextError(f"items[{index}].symbols는 문자열 배열이어야 합니다.")

        source = item.get("source")
        if not isinstance(source, dict):
            raise ResearchContextError(f"items[{index}].source 객체가 필요합니다.")
        if not isinstance(source.get("name"), str) or not source["name"].strip():
            raise ResearchContextError(f"items[{index}].source.name 값이 필요합니다.")
        url = source.get("url")
        parsed_url = urlparse(url) if isinstance(url, str) else None
        if not parsed_url or parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
            raise ResearchContextError(f"items[{index}].source.url 값이 올바르지 않습니다.")
        _aware_datetime(source.get("published_at"), f"items[{index}].source.published_at")
        data = item.get("data")
        if data is not None:
            _validate_structured_data(data, item["category"], index)
    return context


def _validate_structured_data(data: Any, category: str, index: int) -> None:
    if not isinstance(data, dict):
        raise ResearchContextError(f"items[{index}].data는 객체여야 합니다.")
    if category != "fx":
        return
    for field in ("currency", "base_currency", "period"):
        if not isinstance(data.get(field), str) or not data[field].strip():
            raise ResearchContextError(f"items[{index}].data.{field} 값이 필요합니다.")
    quote_unit = data.get("quote_unit")
    if isinstance(quote_unit, bool) or not isinstance(quote_unit, int) or quote_unit < 1:
        raise ResearchContextError(
            f"items[{index}].data.quote_unit 값은 1 이상의 정수여야 합니다."
        )
    try:
        value = Decimal(str(data.get("value")))
    except (InvalidOperation, ValueError) as exc:
        raise ResearchContextError(
            f"items[{index}].data.value 값이 숫자가 아닙니다."
        ) from exc
    if not value.is_finite() or value <= 0:
        raise ResearchContextError(
            f"items[{index}].data.value 값은 0보다 큰 유한한 숫자여야 합니다."
        )


def ensure_research_context_fresh(
    context: dict[str, Any],
    max_age_minutes: int,
    now: datetime | None = None,
) -> None:
    if max_age_minutes < 1:
        raise ResearchContextError("연구 컨텍스트 최대 허용 시간은 1분 이상이어야 합니다.")
    captured_at = _aware_datetime(context.get("captured_at"), "captured_at")
    current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    age = current_time - captured_at.astimezone(timezone.utc)
    if age > timedelta(minutes=max_age_minutes):
        raise ResearchContextError(
            f"연구 컨텍스트가 {max_age_minutes}분보다 오래되었습니다. 새 데이터를 수집하세요."
        )
    if age < timedelta(minutes=-5):
        raise ResearchContextError("연구 컨텍스트 수집 시각이 현재보다 5분 이상 미래입니다.")


def _aware_datetime(value: Any, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise ResearchContextError(f"{field} 값이 ISO 8601 시각이 아닙니다.") from exc
    if parsed.tzinfo is None:
        raise ResearchContextError(f"{field} 값에 시간대가 필요합니다.")
    return parsed
