from __future__ import annotations

import json
import os
import tomllib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from make_me_rich.config import load_dotenv
from make_me_rich.research import validate_research_context


class OfficialDataError(RuntimeError):
    pass


class _JsonClient:
    @staticmethod
    def _get_json(url: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
        request = Request(url, headers=headers or {}, method="GET")
        try:
            with urlopen(request, timeout=30) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            raise OfficialDataError(f"공식 데이터 API HTTP {exc.code} 오류") from exc
        except URLError as exc:
            raise OfficialDataError(f"공식 데이터 API에 연결할 수 없습니다: {exc.reason}") from exc
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OfficialDataError("공식 데이터 API가 유효한 JSON을 반환하지 않았습니다.") from exc
        if not isinstance(payload, dict):
            raise OfficialDataError("공식 데이터 API 응답이 JSON 객체가 아닙니다.")
        return payload


#: ECOS asks for the search window in the units of the series' own cycle, not
#: in dates. A monthly series queried with YYYYMMDD returns nothing.
_ECOS_PERIOD_FORMATS = {"D": "%Y%m%d", "M": "%Y%m", "A": "%Y"}
#: How far back to look when the config does not say. A daily series has a row
#: most days; a monthly one can be two months behind, and an annual one a year.
_ECOS_DEFAULT_LOOKBACK_DAYS = {"D": 7, "M": 400, "Q": 400, "A": 1830}


def _ecos_period(moment: datetime, cycle: str) -> str:
    """The window bound for one end of an ECOS query, in that cycle's units."""
    normalized = cycle.strip().upper()
    if normalized == "Q":
        return f"{moment.year}Q{(moment.month - 1) // 3 + 1}"
    try:
        return moment.strftime(_ECOS_PERIOD_FORMATS[normalized])
    except KeyError as exc:
        raise OfficialDataError(
            f"지원하지 않는 ECOS 주기입니다: {cycle} (D, M, Q, A만 가능)"
        ) from exc


def _series_movement(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Change from the oldest reading in the window to the newest.

    Returns None when the window holds a single reading or an unusable value,
    rather than reporting a move of zero that did not happen.
    """
    if len(rows) < 2:
        return None
    try:
        first = float(rows[0].get("DATA_VALUE"))
        last = float(rows[-1].get("DATA_VALUE"))
    except (TypeError, ValueError):
        return None
    if first == 0:
        return None
    change = last - first
    return {
        "since_period": str(rows[0].get("TIME") or ""),
        "change": f"{change:+.2f}",
        "change_rate": f"{change / abs(first) * 100:+.2f}",
    }


class EcosClient(_JsonClient):
    BASE_URL = "https://ecos.bok.or.kr/api/StatisticSearch"
    #: Rows per request. ECOS pages from the oldest reading in the window, so a
    #: window holding more rows than this puts the newest one - the only row
    #: this class is after - past the end of the first page.
    PAGE_SIZE = 100

    def __init__(self, api_key: str) -> None:
        if not api_key.strip():
            raise OfficialDataError("ECOS_API_KEY가 필요합니다.")
        self.api_key = api_key.strip()

    def fetch_latest(
        self,
        stat_code: str,
        cycle: str,
        item_code: str,
        start: str,
        end: str,
        *,
        item_code2: str | None = None,
        category: str = "fx",
        currency: str | None = None,
        base_currency: str = "KRW",
        quote_unit: int = 1,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        def page(first: int, last: int) -> dict[str, Any]:
            return self._get_json(
                "/".join(
                    (
                        self.BASE_URL,
                        self.api_key,
                        "json",
                        "kr",
                        str(first),
                        str(last),
                        stat_code,
                        cycle,
                        start,
                        end,
                        item_code,
                    )
                    # Some tables are indexed on two dimensions: 주요국제금리
                    # needs both the rate type (IRLT) and the country (USA) to
                    # name one series.
                    + ((item_code2,) if item_code2 else ())
                )
            ).get("StatisticSearch", {})

        search = page(1, self.PAGE_SIZE)
        rows = search.get("row")
        if not isinstance(rows, list) or not rows:
            raise OfficialDataError(f"ECOS 통계 조회 결과가 없습니다: {stat_code}/{item_code}")
        try:
            total = int(search.get("list_total_count") or 0)
        except (TypeError, ValueError):
            total = 0
        if total > self.PAGE_SIZE:
            # A wide `lookback_days` on a daily series overruns one page, and
            # the newest reading is on the last one. Taking the end of page one
            # reported a months-old rate as today's, and order sizes are
            # computed from that rate.
            search = page(total - self.PAGE_SIZE + 1, total)
            paged_rows = search.get("row")
            if not isinstance(paged_rows, list) or not paged_rows:
                raise OfficialDataError(
                    f"ECOS 통계 마지막 페이지를 읽지 못했습니다: {stat_code}/{item_code}"
                )
            rows = paged_rows
        row = rows[-1]
        captured_at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        # The whole window was already fetched to find the latest row. Reporting
        # only that row hides the direction, and a level with no direction is
        # half an indicator: 1,393원 means something different on the way up.
        movement = _series_movement(rows)
        # STAT_NAME is the table, and several series share one table: 국고채 3년
        # and 10년 both live in 시장금리(일별) and arrived as the same title.
        parts = [str(row.get("STAT_NAME") or stat_code)]
        for key in ("ITEM_NAME1", "ITEM_NAME2"):
            item_name = str(row.get(key) or "").strip()
            if item_name and item_name not in " ".join(parts):
                parts.append(item_name)
        name = " · ".join(parts)
        value = str(row.get("DATA_VALUE") or "-")
        unit = str(row.get("UNIT_NAME") or "").strip()
        period = str(row.get("TIME") or end)
        reading = f"{value}{(' ' + unit) if unit else ''}"
        item = {
            "category": category,
            "title": name,
            "summary": (
                f"{period} 기준 {reading}"
                + (f" · {movement['since_period']} 대비 {movement['change']}" if movement else "")
            ),
            "symbols": [],
            "source": {
                "name": "한국은행 ECOS",
                "url": "https://ecos.bok.or.kr/",
                "published_at": captured_at.isoformat(),
            },
        }
        if currency:
            item["data"] = {
                "value": value,
                "period": period,
                "currency": currency,
                "base_currency": base_currency,
                "quote_unit": quote_unit,
            }
            if movement:
                item["data"]["change_rate"] = movement["change_rate"]
        return item


def collect_official_context(
    config_path: Path,
    env_path: Path,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    try:
        config = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, tomllib.TOMLDecodeError) as exc:
        raise OfficialDataError(f"공식 데이터 설정을 읽을 수 없습니다: {config_path}") from exc
    if config.get("version") != 1:
        raise OfficialDataError("지원하지 않는 공식 데이터 설정 버전입니다.")

    load_dotenv(env_path)
    captured_at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    items: list[dict[str, Any]] = []
    configured = False

    ecos = config.get("ecos")
    if isinstance(ecos, dict) and ecos.get("series"):
        configured = True
        client = EcosClient(os.getenv("ECOS_API_KEY", ""))
        for series in _object_list(ecos, "series"):
            cycle = _required_string(series, "cycle")
            lookback = _positive_int(
                series.get(
                    "lookback_days",
                    _ECOS_DEFAULT_LOOKBACK_DAYS.get(cycle.strip().upper(), 7),
                ),
                "ecos.lookback_days",
            )
            start = _ecos_period(captured_at - timedelta(days=lookback), cycle)
            end = _ecos_period(captured_at, cycle)
            category = str(series.get("category") or "fx")
            try:
                items.append(
                    client.fetch_latest(
                        _required_string(series, "stat_code"),
                        cycle,
                        _required_string(series, "item_code"),
                        start,
                        end,
                        item_code2=(
                            _required_string(series, "item_code2")
                            if series.get("item_code2") is not None
                            else None
                        ),
                        category=category,
                        currency=(
                            _required_string(series, "currency")
                            if series.get("currency") is not None
                            else None
                        ),
                        base_currency=str(series.get("base_currency") or "KRW"),
                        quote_unit=_positive_int(
                            series.get("quote_unit", 1), "ecos.quote_unit"
                        ),
                        now=captured_at,
                    )
                )
            except OfficialDataError:
                # An exchange rate is load-bearing: order quantities are computed
                # from it, so a broken one has to stop the run. Everything else
                # is context for the model, and one mistyped statistic code must
                # not take the exchange rate down with it.
                if category == "fx":
                    raise

    if not configured:
        raise OfficialDataError("공식 데이터 설정에 수집할 시계열이나 회사가 없습니다.")
    if not items:
        raise OfficialDataError("공식 데이터 공급자에서 새 연구 항목을 찾지 못했습니다.")
    return validate_research_context(
        {"captured_at": captured_at.isoformat(), "items": items}
    )


def _object_list(section: dict[str, Any], key: str) -> list[dict[str, Any]]:
    value = section.get(key)
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise OfficialDataError(f"{key}는 객체 배열이어야 합니다.")
    return value


def _required_string(values: dict[str, Any], key: str) -> str:
    value = values.get(key)
    if not isinstance(value, str) or not value.strip():
        raise OfficialDataError(f"공식 데이터 설정에 {key} 값이 필요합니다.")
    return value.strip()


def _positive_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise OfficialDataError(f"{field} 값은 1 이상의 정수여야 합니다.")
    return value
