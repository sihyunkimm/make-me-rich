from __future__ import annotations

import json
import os
import time
import tomllib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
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


class EcosClient(_JsonClient):
    BASE_URL = "https://ecos.bok.or.kr/api/StatisticSearch"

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
        category: str = "fx",
        currency: str | None = None,
        base_currency: str = "KRW",
        quote_unit: int = 1,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        url = "/".join(
            (
                self.BASE_URL,
                self.api_key,
                "json",
                "kr",
                "1",
                "100",
                stat_code,
                cycle,
                start,
                end,
                item_code,
            )
        )
        payload = self._get_json(url)
        rows = payload.get("StatisticSearch", {}).get("row")
        if not isinstance(rows, list) or not rows:
            raise OfficialDataError(f"ECOS 통계 조회 결과가 없습니다: {stat_code}/{item_code}")
        row = rows[-1]
        captured_at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        name = str(row.get("STAT_NAME") or stat_code)
        value = str(row.get("DATA_VALUE") or "-")
        unit = str(row.get("UNIT_NAME") or "").strip()
        period = str(row.get("TIME") or end)
        item = {
            "category": category,
            "title": name,
            "summary": f"{period} 기준 {value}{(' ' + unit) if unit else ''}",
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
        return item


class DartClient(_JsonClient):
    BASE_URL = "https://opendart.fss.or.kr/api/list.json"

    def __init__(self, api_key: str) -> None:
        if not api_key.strip():
            raise OfficialDataError("DART_API_KEY가 필요합니다.")
        self.api_key = api_key.strip()

    def fetch_filings(
        self,
        corp_code: str,
        symbol: str,
        start: str,
        end: str,
    ) -> list[dict[str, Any]]:
        query = urlencode(
            {
                "crtfc_key": self.api_key,
                "corp_code": corp_code,
                "bgn_de": start,
                "end_de": end,
                "page_count": 100,
            }
        )
        payload = self._get_json(f"{self.BASE_URL}?{query}")
        status = str(payload.get("status") or "")
        if status == "013":
            return []
        if status != "000":
            raise OfficialDataError(
                f"OpenDART 오류 {status or '-'}: {payload.get('message') or '사유 없음'}"
            )

        items = []
        for filing in payload.get("list") or []:
            receipt = str(filing.get("rcept_no") or "")
            receipt_date = _compact_date(str(filing.get("rcept_dt") or ""))
            company = str(filing.get("corp_name") or symbol)
            report = str(filing.get("report_nm") or "공시")
            items.append(
                {
                    "category": "filing",
                    "title": f"{company} {report}",
                    "summary": f"금융감독원 전자공시 접수번호 {receipt}",
                    "symbols": [symbol],
                    "source": {
                        "name": "금융감독원 OpenDART",
                        "url": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={receipt}",
                        "published_at": receipt_date,
                    },
                }
            )
        return items


class SecClient(_JsonClient):
    BASE_URL = "https://data.sec.gov/submissions"

    def __init__(
        self,
        user_agent: str,
        *,
        monotonic: Any = time.monotonic,
        sleep: Any = time.sleep,
    ) -> None:
        if "@" not in user_agent or " " not in user_agent.strip():
            raise OfficialDataError(
                "SEC_USER_AGENT에는 프로젝트 또는 조직 이름과 연락 이메일이 필요합니다."
            )
        self.user_agent = user_agent.strip()
        self._monotonic = monotonic
        self._sleep = sleep
        self._next_request_at = 0.0

    def fetch_filings(
        self,
        cik: str,
        symbol: str,
        *,
        forms: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        self._wait_for_rate_limit()
        normalized_cik = cik.zfill(10)
        payload = self._get_json(
            f"{self.BASE_URL}/CIK{normalized_cik}.json",
            {"User-Agent": self.user_agent},
        )
        recent = payload.get("filings", {}).get("recent", {})
        accessions = recent.get("accessionNumber") or []
        filing_dates = recent.get("filingDate") or []
        form_values = recent.get("form") or []
        documents = recent.get("primaryDocument") or []
        if not all(
            isinstance(values, list)
            for values in (accessions, filing_dates, form_values, documents)
        ):
            raise OfficialDataError("SEC submissions 응답 형식이 올바르지 않습니다.")

        company = str(payload.get("name") or symbol)
        items = []
        for accession, filing_date, form, document in zip(
            accessions, filing_dates, form_values, documents
        ):
            if forms and str(form) not in forms:
                continue
            accession = str(accession)
            archive_cik = str(int(normalized_cik))
            archive_accession = accession.replace("-", "")
            items.append(
                {
                    "category": "filing",
                    "title": f"{company} {form}",
                    "summary": f"SEC EDGAR {form} filing ({filing_date})",
                    "symbols": [symbol],
                    "source": {
                        "name": "U.S. SEC EDGAR",
                        "url": (
                            "https://www.sec.gov/Archives/edgar/data/"
                            f"{archive_cik}/{archive_accession}/{document}"
                        ),
                        "published_at": f"{filing_date}T00:00:00+00:00",
                    },
                }
            )
        return items

    def _wait_for_rate_limit(self) -> None:
        now = self._monotonic()
        wait_seconds = self._next_request_at - now
        if wait_seconds > 0:
            self._sleep(wait_seconds)
            now = self._monotonic()
        self._next_request_at = max(now, self._next_request_at) + 0.11


def _compact_date(value: str) -> str:
    try:
        parsed = datetime.strptime(value, "%Y%m%d").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise OfficialDataError(f"공시 접수일이 올바르지 않습니다: {value}") from exc
    return parsed.isoformat()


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
            lookback = _positive_int(series.get("lookback_days", 7), "ecos.lookback_days")
            start = (captured_at - timedelta(days=lookback)).strftime("%Y%m%d")
            end = captured_at.strftime("%Y%m%d")
            items.append(
                client.fetch_latest(
                    _required_string(series, "stat_code"),
                    _required_string(series, "cycle"),
                    _required_string(series, "item_code"),
                    start,
                    end,
                    category=str(series.get("category") or "fx"),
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

    dart = config.get("dart")
    if isinstance(dart, dict) and dart.get("companies"):
        configured = True
        client = DartClient(os.getenv("DART_API_KEY", ""))
        lookback = _positive_int(dart.get("lookback_days", 3), "dart.lookback_days")
        start = (captured_at - timedelta(days=lookback)).strftime("%Y%m%d")
        end = captured_at.strftime("%Y%m%d")
        for company in _object_list(dart, "companies"):
            symbol = _required_string(company, "symbol")
            filings = client.fetch_filings(
                _required_string(company, "corp_code"), symbol, start, end
            )
            items.extend(
                filings
                or [
                    _no_filing_item(
                        "금융감독원 OpenDART",
                        symbol,
                        f"{start}~{end} 조회 기간 내 새 공시 없음",
                        "https://dart.fss.or.kr/",
                        captured_at,
                    )
                ]
            )

    sec = config.get("sec")
    if isinstance(sec, dict) and sec.get("companies"):
        configured = True
        client = SecClient(os.getenv("SEC_USER_AGENT", ""))
        lookback = _positive_int(sec.get("lookback_days", 3), "sec.lookback_days")
        cutoff = (captured_at - timedelta(days=lookback)).date().isoformat()
        max_items = _positive_int(sec.get("max_items_per_company", 20), "sec.max_items_per_company")
        companies = _object_list(sec, "companies")
        for company in companies:
            raw_forms = company.get("forms", ["8-K", "10-Q", "10-K", "6-K", "20-F"])
            if not isinstance(raw_forms, list) or any(
                not isinstance(value, str) or not value for value in raw_forms
            ):
                raise OfficialDataError("sec.companies.forms는 문자열 배열이어야 합니다.")
            filings = client.fetch_filings(
                _required_string(company, "cik"),
                _required_string(company, "symbol"),
                forms=set(raw_forms),
            )
            recent = [
                item
                for item in filings
                if str(item.get("source", {}).get("published_at", ""))[:10] >= cutoff
            ]
            items.extend(
                recent[:max_items]
                or [
                    _no_filing_item(
                        "U.S. SEC EDGAR",
                        _required_string(company, "symbol"),
                        f"최근 {lookback}일 내 지정 양식 공시 없음",
                        (
                            "https://data.sec.gov/submissions/"
                            f"CIK{_required_string(company, 'cik').zfill(10)}.json"
                        ),
                        captured_at,
                    )
                ]
            )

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


def _no_filing_item(
    source_name: str,
    symbol: str,
    summary: str,
    url: str,
    captured_at: datetime,
) -> dict[str, Any]:
    return {
        "category": "filing",
        "title": f"{symbol} 공식 공시 확인",
        "summary": summary,
        "symbols": [symbol],
        "source": {
            "name": source_name,
            "url": url,
            "published_at": captured_at.isoformat(),
        },
    }
