from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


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
        return {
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

    def __init__(self, user_agent: str) -> None:
        if "@" not in user_agent or " " not in user_agent.strip():
            raise OfficialDataError(
                "SEC_USER_AGENT에는 앱 이름과 연락 이메일이 필요합니다."
            )
        self.user_agent = user_agent.strip()

    def fetch_filings(
        self,
        cik: str,
        symbol: str,
        *,
        forms: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        normalized_cik = cik.zfill(10)
        payload = self._get_json(
            f"{self.BASE_URL}/CIK{normalized_cik}.json",
            {
                "User-Agent": self.user_agent,
                "Accept-Encoding": "gzip, deflate",
            },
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


def _compact_date(value: str) -> str:
    try:
        parsed = datetime.strptime(value, "%Y%m%d").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise OfficialDataError(f"공시 접수일이 올바르지 않습니다: {value}") from exc
    return parsed.isoformat()
