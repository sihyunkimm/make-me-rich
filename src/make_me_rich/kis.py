from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from http.client import HTTPException
from pathlib import Path
from threading import Event, Lock
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from make_me_rich.config import KisSettings


class KisApiError(RuntimeError):
    pass


class KisRequestCanceled(RuntimeError):
    """The run this client belongs to was canceled between requests.

    Deliberately not a `KisApiError`: the planning code treats those as "this
    one symbol is unavailable, carry on with the rest", which is the opposite
    of what a canceled run wants.
    """


#: Every candidate is a KRX instrument and the planner is handed nothing
#: else, so no overseas order can be built. The request bodies and TR ids
#: that used to send one are gone rather than guarded: a path that cannot be
#: reached is a path that goes wrong unnoticed, and this one had carried the
#: live 미국 매도 TR id in its 모의투자 table for as long as it existed. Git
#: history holds it if overseas trading is ever supported again.
_OVERSEAS_ORDERS_REMOVED = (
    "이 애플리케이션은 KRX 주문만 제출합니다. 해외 주문은 지원하지 않습니다."
)


_SHARED_RATE_LOCK = Lock()
_SHARED_NEXT_REQUEST_AT = {"paper": 0.0, "live": 0.0}

#: Daily bars are settled history. The only row that can still move is the
#: newest one, and the trend built from them replaces that row with the live
#: quote anyway, so a symbol's history is worth one request per day however
#: many plans get built. The cache is module level because every plan run
#: constructs its own client, and it is dropped whole when the date rolls. The
#: broker's own name for the symbol rides along because it arrives in the same
#: response, and a cache hit must not be the reason a plan loses it.
_DAILY_CLOSES_LOCK = Lock()
_DAILY_CLOSES: dict[tuple[str, str, int], tuple[str, list[str]]] = {}
_DAILY_CLOSES_DATE: date | None = None


@dataclass(frozen=True)
class KisResponse:
    body: dict[str, Any]
    headers: dict[str, str]


class KisClient:
    def __init__(
        self,
        settings: KisSettings,
        cache_dir: Path = Path(".cache"),
        *,
        monotonic: Any = time.monotonic,
        sleep: Any = time.sleep,
        cancel_event: Event | None = None,
    ) -> None:
        self.settings = settings
        self.cache_dir = cache_dir
        self._monotonic = monotonic
        self._sleep = sleep
        self._cancel_event = cancel_event
        self._minimum_request_interval = 1.25 if settings.environment == "paper" else 0.12
        self._next_request_at = 0.0
        self._use_shared_rate_limit = monotonic is time.monotonic and sleep is time.sleep

    @property
    def token_cache_path(self) -> Path:
        return self.cache_dir / f"kis_token_{self.settings.environment}.json"

    def get_access_token(self, force_refresh: bool = False) -> str:
        if not force_refresh:
            cached = self._read_cached_token()
            if cached:
                return cached

        response = self._request_json(
            "POST",
            "/oauth2/tokenP",
            body={
                "grant_type": "client_credentials",
                "appkey": self.settings.app_key,
                "appsecret": self.settings.app_secret,
            },
        )
        token = response.body.get("access_token")
        if not token:
            raise KisApiError("KIS 토큰 응답에 access_token이 없습니다.")

        expires_at = self._parse_expiry(response.body)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.token_cache_path.write_text(
            json.dumps({"access_token": token, "expires_at": expires_at.isoformat()}),
            encoding="utf-8",
        )
        return str(token)

    def get_domestic_balance(self) -> dict[str, Any]:
        token = self.get_access_token()
        positions: list[dict[str, Any]] = []
        summary: list[dict[str, Any]] = []
        fk100 = ""
        nk100 = ""
        tr_cont = ""

        for _ in range(10):
            response = self._request_json(
                "GET",
                "/uapi/domestic-stock/v1/trading/inquire-balance",
                headers={
                    "authorization": f"Bearer {token}",
                    "appkey": self.settings.app_key,
                    "appsecret": self.settings.app_secret,
                    "tr_id": self.settings.balance_tr_id,
                    "custtype": "P",
                    "tr_cont": tr_cont,
                },
                query={
                    "CANO": self.settings.account_number,
                    "ACNT_PRDT_CD": self.settings.account_product_code,
                    "AFHR_FLPR_YN": "N",
                    "OFL_YN": "",
                    "INQR_DVSN": "02",
                    "UNPR_DVSN": "01",
                    "FUND_STTL_ICLD_YN": "N",
                    "FNCG_AMT_AUTO_RDPT_YN": "N",
                    "PRCS_DVSN": "00",
                    "CTX_AREA_FK100": fk100,
                    "CTX_AREA_NK100": nk100,
                },
            )
            self._ensure_success(response.body)
            positions.extend(response.body.get("output1") or [])
            summary = response.body.get("output2") or summary

            continuation = response.headers.get("tr_cont", "").upper()
            if continuation not in {"M", "F"}:
                break
            fk100 = str(response.body.get("ctx_area_fk100", ""))
            nk100 = str(response.body.get("ctx_area_nk100", ""))
            tr_cont = "N"
        else:
            raise KisApiError("KIS 잔고 연속조회가 10회를 초과했습니다.")

        return {"positions": positions, "summary": summary}

    def get_overseas_balance(self, exchange: str, currency: str) -> dict[str, Any]:
        token = self.get_access_token()
        positions: list[dict[str, Any]] = []
        summary: list[dict[str, Any]] = []
        fk200 = ""
        nk200 = ""
        tr_cont = ""

        for _ in range(10):
            response = self._request_json(
                "GET",
                "/uapi/overseas-stock/v1/trading/inquire-balance",
                headers={
                    "authorization": f"Bearer {token}",
                    "appkey": self.settings.app_key,
                    "appsecret": self.settings.app_secret,
                    "tr_id": self.settings.overseas_balance_tr_id,
                    "custtype": "P",
                    "tr_cont": tr_cont,
                },
                query={
                    "CANO": self.settings.account_number,
                    "ACNT_PRDT_CD": self.settings.account_product_code,
                    "OVRS_EXCG_CD": exchange.upper(),
                    "TR_CRCY_CD": currency.upper(),
                    "CTX_AREA_FK200": fk200,
                    "CTX_AREA_NK200": nk200,
                },
            )
            self._ensure_success(response.body)
            positions.extend(self._as_list(response.body.get("output1")))
            current_summary = self._as_list(response.body.get("output2"))
            summary = current_summary or summary

            continuation = response.headers.get("tr_cont", "").upper()
            if continuation not in {"M", "F"}:
                break
            fk200 = str(response.body.get("ctx_area_fk200", ""))
            nk200 = str(response.body.get("ctx_area_nk200", ""))
            tr_cont = "N"
        else:
            raise KisApiError("KIS 해외 잔고 연속조회가 10회를 초과했습니다.")

        return {
            "exchange": exchange.upper(),
            "currency": currency.upper(),
            "positions": positions,
            "summary": summary,
        }

    def get_overseas_present_balance(self) -> dict[str, list[dict[str, Any]]]:
        token = self.get_access_token()
        response = self._request_json(
            "GET",
            "/uapi/overseas-stock/v1/trading/inquire-present-balance",
            headers={
                "authorization": f"Bearer {token}",
                "appkey": self.settings.app_key,
                "appsecret": self.settings.app_secret,
                "tr_id": (
                    "VTRP6504R"
                    if self.settings.environment == "paper"
                    else "CTRP6504R"
                ),
                "custtype": "P",
            },
            query={
                "CANO": self.settings.account_number,
                "ACNT_PRDT_CD": self.settings.account_product_code,
                "WCRC_FRCR_DVSN_CD": "01",
                "NATN_CD": "000",
                "TR_MKET_CD": "00",
                "INQR_DVSN_CD": "00",
            },
        )
        self._ensure_success(response.body)
        return {
            "positions": self._as_list(response.body.get("output1")),
            "cash": self._as_list(response.body.get("output2")),
            "summary": self._as_list(response.body.get("output3")),
        }

    def get_domestic_quote(self, symbol: str) -> dict[str, Any]:
        token = self.get_access_token()
        response = self._request_json(
            "GET",
            "/uapi/domestic-stock/v1/quotations/inquire-price",
            headers={
                "authorization": f"Bearer {token}",
                "appkey": self.settings.app_key,
                "appsecret": self.settings.app_secret,
                "tr_id": "FHKST01010100",
                "custtype": "P",
            },
            query={
                "FID_COND_MRKT_DIV_CODE": "J",
                "FID_INPUT_ISCD": symbol,
            },
        )
        self._ensure_success(response.body)
        return self._require_output_object(response.body)

    #: KIS uses a shorter exchange code for quote lookups than for balances.
    QUOTE_EXCHANGE_CODES = {
        "NASD": "NAS",
        "NYSE": "NYS",
        "AMEX": "AMS",
        "SEHK": "HKS",
        "SHAA": "SHS",
        "SZAA": "SZS",
        "TKSE": "TSE",
        "HASE": "HSX",
        "VNSE": "HNX",
    }

    def get_overseas_quote(self, exchange: str, symbol: str) -> dict[str, Any]:
        try:
            quote_exchange = self.QUOTE_EXCHANGE_CODES[exchange.upper()]
        except KeyError as exc:
            raise KisApiError(f"현재가 조회를 지원하지 않는 해외 거래소입니다: {exchange}") from exc

        token = self.get_access_token()
        response = self._request_json(
            "GET",
            "/uapi/overseas-price/v1/quotations/price",
            headers={
                "authorization": f"Bearer {token}",
                "appkey": self.settings.app_key,
                "appsecret": self.settings.app_secret,
                "tr_id": "HHDFS00000300",
                "custtype": "P",
            },
            query={"AUTH": "", "EXCD": quote_exchange, "SYMB": symbol},
        )
        self._ensure_success(response.body)
        return self._require_output_object(response.body)

    #: Daily-close field names KIS uses, domestic and overseas respectively.
    DAILY_CLOSE_KEYS = ("stck_clpr", "clos", "ovrs_nmix_prpr", "last")

    @classmethod
    def _daily_closes(cls, rows: object) -> list[str]:
        """Pull the close price out of a daily-chart response, newest first.

        KIS names this field differently per endpoint, and an unknown shape must
        not break planning, so anything unrecognized yields an empty history.
        """
        if not isinstance(rows, list):
            return []
        closes = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            for key in cls.DAILY_CLOSE_KEYS:
                value = row.get(key)
                if value not in (None, ""):
                    closes.append(str(value))
                    break
        return closes

    def get_domestic_daily_chart(
        self, symbol: str, days: int = 30
    ) -> tuple[str, list[str]]:
        """The broker's name for a KRX symbol, and its recent daily closes.

        The name is what makes a mistyped code visible before it is approved,
        and unlike the quote endpoint - which returns no product name at all in
        the paper environment - this one carries it in both. It costs nothing
        extra: planning already makes this request for every quoted symbol.
        """
        end = date.today()
        cached = self._cached_daily_closes(symbol, days, end)
        if cached is not None:
            return cached
        token = self.get_access_token()
        start = end - timedelta(days=max(days, 1) * 2)
        response = self._request_json(
            "GET",
            "/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice",
            headers={
                "authorization": f"Bearer {token}",
                "appkey": self.settings.app_key,
                "appsecret": self.settings.app_secret,
                "tr_id": "FHKST03010100",
                "custtype": "P",
            },
            query={
                "FID_COND_MRKT_DIV_CODE": "J",
                "FID_INPUT_ISCD": symbol,
                "FID_INPUT_DATE_1": start.strftime("%Y%m%d"),
                "FID_INPUT_DATE_2": end.strftime("%Y%m%d"),
                "FID_PERIOD_DIV_CODE": "D",
                "FID_ORG_ADJ_PRC": "0",
            },
        )
        self._ensure_success(response.body)
        closes = self._daily_closes(response.body.get("output2"))[:days]
        summary = response.body.get("output1")
        name = str(
            (summary.get("hts_kor_isnm") if isinstance(summary, dict) else "")
            or ""
        ).strip()
        self._store_daily_closes(symbol, days, end, name, closes)
        return name, closes

    def _cached_daily_closes(
        self, symbol: str, days: int, today: date
    ) -> tuple[str, list[str]] | None:
        global _DAILY_CLOSES_DATE
        with _DAILY_CLOSES_LOCK:
            if _DAILY_CLOSES_DATE != today:
                _DAILY_CLOSES.clear()
                _DAILY_CLOSES_DATE = today
            return _DAILY_CLOSES.get((self.settings.environment, symbol, days))

    def _store_daily_closes(
        self,
        symbol: str,
        days: int,
        today: date,
        name: str,
        closes: list[str],
    ) -> None:
        with _DAILY_CLOSES_LOCK:
            if _DAILY_CLOSES_DATE == today:
                _DAILY_CLOSES[(self.settings.environment, symbol, days)] = (
                    name,
                    closes,
                )

    def get_overseas_daily_closes(
        self, exchange: str, symbol: str, days: int = 30
    ) -> list[str]:
        """Recent daily closes for an overseas symbol, newest first."""
        try:
            quote_exchange = self.QUOTE_EXCHANGE_CODES[exchange.upper()]
        except KeyError as exc:
            raise KisApiError(
                f"일별 시세를 지원하지 않는 해외 거래소입니다: {exchange}"
            ) from exc
        token = self.get_access_token()
        response = self._request_json(
            "GET",
            "/uapi/overseas-price/v1/quotations/dailyprice",
            headers={
                "authorization": f"Bearer {token}",
                "appkey": self.settings.app_key,
                "appsecret": self.settings.app_secret,
                "tr_id": "HHDFS76240000",
                "custtype": "P",
            },
            query={
                "AUTH": "",
                "EXCD": quote_exchange,
                "SYMB": symbol,
                "GUBN": "0",
                "BYMD": "",
                "MODP": "1",
            },
        )
        self._ensure_success(response.body)
        return self._daily_closes(response.body.get("output2"))[:days]

    def submit_paper_order(self, order: dict[str, Any]) -> dict[str, Any]:
        if self.settings.environment != "paper":
            raise KisApiError("paper 환경에서만 모의주문을 제출할 수 있습니다.")
        side = str(order.get("side") or "")
        if side not in {"BUY", "SELL"}:
            raise KisApiError("주문 방향은 BUY 또는 SELL이어야 합니다.")
        market = str(order.get("market") or "")
        token = self.get_access_token()
        headers = {
            "authorization": f"Bearer {token}",
            "appkey": self.settings.app_key,
            "appsecret": self.settings.app_secret,
            "custtype": "P",
        }
        if market == "KRX":
            headers["tr_id"] = "VTTC0012U" if side == "BUY" else "VTTC0011U"
            path = "/uapi/domestic-stock/v1/trading/order-cash"
            body = {
                "CANO": self.settings.account_number,
                "ACNT_PRDT_CD": self.settings.account_product_code,
                "PDNO": str(order["symbol"]),
                "ORD_DVSN": "00",
                "ORD_QTY": str(order["quantity"]),
                "ORD_UNPR": str(order["limit_price"]),
                "EXCG_ID_DVSN_CD": "KRX",
                "SLL_TYPE": "01" if side == "SELL" else "",
                "CNDT_PRIC": "",
            }
        else:
            raise KisApiError(_OVERSEAS_ORDERS_REMOVED)
        response = self._request_json("POST", path, headers=headers, body=body)
        self._ensure_success(response.body)
        output = self._require_output_object(response.body)
        order_number = output.get("ODNO")
        if not order_number:
            raise KisApiError("KIS 모의주문 응답에 주문번호가 없습니다.")
        return {
            "broker_order_number": str(order_number),
            "order_time": str(output.get("ORD_TMD") or ""),
            "branch_number": str(output.get("KRX_FWDG_ORD_ORGNO") or ""),
        }

    def submit_order(self, order: dict[str, Any]) -> dict[str, Any]:
        if self.settings.environment == "paper":
            return self.submit_paper_order(order)
        side = str(order.get("side") or "")
        market = str(order.get("market") or "")
        if side not in {"BUY", "SELL"}:
            raise KisApiError("주문 방향은 BUY 또는 SELL이어야 합니다.")
        token = self.get_access_token()
        headers = {
            "authorization": f"Bearer {token}",
            "appkey": self.settings.app_key,
            "appsecret": self.settings.app_secret,
            "custtype": "P",
        }
        if market == "KRX":
            headers["tr_id"] = "TTTC0802U" if side == "BUY" else "TTTC0801U"
            path = "/uapi/domestic-stock/v1/trading/order-cash"
            body = {
                "CANO": self.settings.account_number,
                "ACNT_PRDT_CD": self.settings.account_product_code,
                "PDNO": str(order["symbol"]),
                "ORD_DVSN": "00",
                "ORD_QTY": str(order["quantity"]),
                "ORD_UNPR": str(order["limit_price"]),
            }
        else:
            raise KisApiError(_OVERSEAS_ORDERS_REMOVED)
        response = self._request_json("POST", path, headers=headers, body=body)
        self._ensure_success(response.body)
        output = self._require_output_object(response.body)
        order_number = output.get("ODNO")
        if not order_number:
            raise KisApiError("KIS 주문 응답에 주문번호가 없습니다.")
        return {
            "broker_order_number": str(order_number),
            "order_time": str(output.get("ORD_TMD") or ""),
            "branch_number": str(output.get("KRX_FWDG_ORD_ORGNO") or ""),
        }

    def cancel_order(self, order: dict[str, Any]) -> dict[str, Any]:
        order_number = str(order.get("broker_order_number") or "").strip()
        if not order_number:
            raise KisApiError("취소할 KIS 주문번호가 없습니다.")
        remaining_quantity = int(order.get("quantity") or 0) - int(
            order.get("filled_quantity") or 0
        )
        if remaining_quantity <= 0:
            raise KisApiError("이미 전량 체결된 주문은 취소할 수 없습니다.")

        market = str(order.get("market") or "")
        token = self.get_access_token()
        headers = {
            "authorization": f"Bearer {token}",
            "appkey": self.settings.app_key,
            "appsecret": self.settings.app_secret,
            "custtype": "P",
        }
        if market == "KRX":
            organization_number = str(
                order.get("broker_order_org_number") or ""
            ).strip()
            if not organization_number:
                raise KisApiError("국내 주문 취소에 필요한 주문 지점번호가 없습니다.")
            headers["tr_id"] = (
                "VTTC0013U" if self.settings.environment == "paper" else "TTTC0013U"
            )
            path = "/uapi/domestic-stock/v1/trading/order-rvsecncl"
            body = {
                "CANO": self.settings.account_number,
                "ACNT_PRDT_CD": self.settings.account_product_code,
                "KRX_FWDG_ORD_ORGNO": organization_number,
                "ORGN_ODNO": order_number,
                "ORD_DVSN": "00",
                "RVSE_CNCL_DVSN_CD": "02",
                "ORD_QTY": str(remaining_quantity),
                "ORD_UNPR": "0",
                "QTY_ALL_ORD_YN": "Y",
                "EXCG_ID_DVSN_CD": "KRX",
            }
        else:
            raise KisApiError(_OVERSEAS_ORDERS_REMOVED)
        response = self._request_json("POST", path, headers=headers, body=body)
        self._ensure_success(response.body)
        output = self._require_output_object(response.body)
        return {
            "broker_order_number": str(output.get("ODNO") or order_number),
            "order_time": str(output.get("ORD_TMD") or ""),
        }

    def get_order_history(
        self,
        market: str,
        start_date: date,
        end_date: date,
    ) -> list[dict[str, Any]]:
        if market == "KRX":
            return self._get_domestic_order_history(start_date, end_date)
        return self._get_overseas_order_history(start_date, end_date)

    def _get_domestic_order_history(
        self, start_date: date, end_date: date
    ) -> list[dict[str, Any]]:
        token = self.get_access_token()
        rows: list[dict[str, Any]] = []
        fk100 = ""
        nk100 = ""
        tr_cont = ""
        for _ in range(10):
            response = self._request_json(
                "GET",
                "/uapi/domestic-stock/v1/trading/inquire-daily-ccld",
                headers={
                    "authorization": f"Bearer {token}",
                    "appkey": self.settings.app_key,
                    "appsecret": self.settings.app_secret,
                    "tr_id": (
                        "VTTC0081R"
                        if self.settings.environment == "paper"
                        else "TTTC0081R"
                    ),
                    "custtype": "P",
                    "tr_cont": tr_cont,
                },
                query={
                    "CANO": self.settings.account_number,
                    "ACNT_PRDT_CD": self.settings.account_product_code,
                    "INQR_STRT_DT": start_date.strftime("%Y%m%d"),
                    "INQR_END_DT": end_date.strftime("%Y%m%d"),
                    "SLL_BUY_DVSN_CD": "00",
                    "PDNO": "",
                    "CCLD_DVSN": "00",
                    "INQR_DVSN": "00",
                    "INQR_DVSN_3": "00",
                    "ORD_GNO_BRNO": "",
                    "ODNO": "",
                    "INQR_DVSN_1": "",
                    "CTX_AREA_FK100": fk100,
                    "CTX_AREA_NK100": nk100,
                    "EXCG_ID_DVSN_CD": "KRX",
                },
            )
            self._ensure_success(response.body)
            rows.extend(self._as_list(response.body.get("output1")))
            if response.headers.get("tr_cont", "").upper() not in {"M", "F"}:
                break
            fk100 = str(response.body.get("ctx_area_fk100") or "")
            nk100 = str(response.body.get("ctx_area_nk100") or "")
            tr_cont = "N"
        else:
            raise KisApiError("KIS 국내 체결내역 연속조회가 10회를 초과했습니다.")
        return [self._normalize_domestic_execution(row) for row in rows]

    def _get_overseas_order_history(
        self, start_date: date, end_date: date
    ) -> list[dict[str, Any]]:
        token = self.get_access_token()
        rows: list[dict[str, Any]] = []
        fk200 = ""
        nk200 = ""
        tr_cont = ""
        for _ in range(10):
            response = self._request_json(
                "GET",
                "/uapi/overseas-stock/v1/trading/inquire-ccnl",
                headers={
                    "authorization": f"Bearer {token}",
                    "appkey": self.settings.app_key,
                    "appsecret": self.settings.app_secret,
                    "tr_id": (
                        "VTTS3035R"
                        if self.settings.environment == "paper"
                        else "TTTS3035R"
                    ),
                    "custtype": "P",
                    "tr_cont": tr_cont,
                },
                query={
                    "CANO": self.settings.account_number,
                    "ACNT_PRDT_CD": self.settings.account_product_code,
                    "PDNO": "",
                    "ORD_STRT_DT": start_date.strftime("%Y%m%d"),
                    "ORD_END_DT": end_date.strftime("%Y%m%d"),
                    "SLL_BUY_DVSN": "00",
                    "CCLD_NCCS_DVSN": "00",
                    "OVRS_EXCG_CD": "",
                    "SORT_SQN": "DS",
                    "ORD_DT": "",
                    "ORD_GNO_BRNO": "",
                    "ODNO": "",
                    "CTX_AREA_NK200": nk200,
                    "CTX_AREA_FK200": fk200,
                },
            )
            self._ensure_success(response.body)
            rows.extend(self._as_list(response.body.get("output")))
            if response.headers.get("tr_cont", "").upper() not in {"M", "F"}:
                break
            nk200 = str(response.body.get("ctx_area_nk200") or "")
            fk200 = str(response.body.get("ctx_area_fk200") or "")
            tr_cont = "N"
        else:
            raise KisApiError("KIS 해외 체결내역 연속조회가 10회를 초과했습니다.")
        return [self._normalize_overseas_execution(row) for row in rows]

    @staticmethod
    def _normalize_domestic_execution(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "broker_order_number": str(row.get("odno") or ""),
            "symbol": str(row.get("pdno") or ""),
            "ordered_quantity": int(row.get("ord_qty") or 0),
            "filled_quantity": int(row.get("tot_ccld_qty") or 0),
            "average_fill_price": str(row.get("avg_prvs") or "0"),
            "remaining_quantity": int(row.get("rmn_qty") or 0),
            "canceled": str(row.get("cncl_yn") or "N").upper() == "Y",
            "rejected": int(row.get("rjct_qty") or 0) > 0,
        }

    @staticmethod
    def _normalize_overseas_execution(row: dict[str, Any]) -> dict[str, Any]:
        status = str(row.get("prcs_stat_name") or "")
        correction_type = str(row.get("rvse_cncl_dvsn_name") or "")
        return {
            "broker_order_number": str(row.get("odno") or ""),
            "original_order_number": str(row.get("orgn_odno") or ""),
            "symbol": str(row.get("pdno") or ""),
            "ordered_quantity": int(row.get("ft_ord_qty") or 0),
            "filled_quantity": int(row.get("ft_ccld_qty") or 0),
            "average_fill_price": str(row.get("ft_ccld_unpr3") or "0"),
            "remaining_quantity": int(row.get("nccs_qty") or 0),
            "canceled": (
                "취소" in status
                or "취소" in correction_type
                or "CANCEL" in status.upper()
                or "CANCEL" in correction_type.upper()
            ),
            "rejected": bool(row.get("rjct_rson")) or "거부" in status,
        }

    def _read_cached_token(self) -> str | None:
        try:
            cached = json.loads(self.token_cache_path.read_text(encoding="utf-8"))
            expires_at = datetime.fromisoformat(cached["expires_at"])
            if expires_at > datetime.now(timezone.utc) + timedelta(minutes=5):
                return str(cached["access_token"])
        except (FileNotFoundError, KeyError, TypeError, ValueError, json.JSONDecodeError):
            return None
        return None

    @staticmethod
    def _parse_expiry(body: dict[str, Any]) -> datetime:
        explicit = body.get("access_token_token_expired")
        if explicit:
            try:
                return datetime.strptime(str(explicit), "%Y-%m-%d %H:%M:%S").replace(
                    tzinfo=timezone(timedelta(hours=9))
                ).astimezone(timezone.utc)
            except ValueError:
                pass
        seconds = int(body.get("expires_in", 86400))
        return datetime.now(timezone.utc) + timedelta(seconds=seconds)

    @staticmethod
    def _ensure_success(body: dict[str, Any]) -> None:
        if str(body.get("rt_cd", "0")) != "0":
            code = body.get("msg_cd", "UNKNOWN")
            message = body.get("msg1", "KIS API 요청이 실패했습니다.")
            raise KisApiError(f"KIS API 오류 [{code}]: {message}")

    @staticmethod
    def _as_list(value: Any) -> list[dict[str, Any]]:
        if not value:
            return []
        return value if isinstance(value, list) else [value]

    @staticmethod
    def _require_output_object(body: dict[str, Any]) -> dict[str, Any]:
        output = body.get("output")
        if not isinstance(output, dict):
            raise KisApiError("KIS 현재가 응답에 output 객체가 없습니다.")
        return output

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        query: dict[str, str] | None = None,
        body: dict[str, str] | None = None,
    ) -> KisResponse:
        url = f"{self.settings.base_url}{path}"
        if query:
            url = f"{url}?{urlencode(query)}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request_headers = {"Content-Type": "application/json", "Accept": "application/json"}
        request_headers.update(headers or {})
        request = Request(url, data=data, headers=request_headers, method=method)
        max_attempts = 5
        for attempt in range(max_attempts):
            if self._cancel_event is not None and self._cancel_event.is_set():
                # Cancel raises in the thread that started this work, not in
                # this one, so without this check the abandoned worker keeps
                # spending the account's request budget on a plan nobody wants
                # - and the run that replaces it waits behind those requests.
                raise KisRequestCanceled(
                    "계획 생성이 취소되어 KIS 조회를 중단했습니다."
                )
            self._wait_for_rate_limit()
            try:
                with urlopen(request, timeout=15) as raw_response:
                    response_body = json.loads(raw_response.read().decode("utf-8"))
                    response_headers = {
                        key.lower(): value for key, value in raw_response.headers.items()
                    }
                    return KisResponse(response_body, response_headers)
            except HTTPError as exc:
                detail: dict[str, Any] = {}
                try:
                    detail = json.loads(exc.read().decode("utf-8"))
                    message = (
                        detail.get("msg1")
                        or detail.get("error_description")
                        or "HTTP 오류"
                    )
                except (UnicodeDecodeError, json.JSONDecodeError):
                    message = "HTTP 오류"
                rate_limited = "초당 거래건수" in message or str(
                    detail.get("msg_cd") or ""
                ) == "EGW00201"
                retryable = rate_limited or 500 <= exc.code < 600
                if retryable and attempt < max_attempts - 1:
                    self._sleep(2.0 * (attempt + 1))
                    continue
                if retryable:
                    if not rate_limited:
                        raise KisApiError(
                            "KIS 서버가 잠시 혼잡해 여러 번 재시도했지만 완료하지 못했어요."
                        ) from exc
                    raise KisApiError(
                        "KIS 요청이 몰려 조회를 잠시 멈췄어요. 잠시 후 다시 시도해 주세요."
                    ) from exc
                raise KisApiError(f"KIS API HTTP {exc.code}: {message}") from exc
            except URLError as exc:
                if attempt < max_attempts - 1:
                    self._sleep(1.0 * (attempt + 1))
                    continue
                raise KisApiError(
                    "KIS 서버에 잠시 연결되지 않았어요. 잠시 후 다시 시도해 주세요."
                ) from exc
            except TimeoutError as exc:
                if attempt < max_attempts - 1:
                    self._sleep(1.0 * (attempt + 1))
                    continue
                raise KisApiError(
                    "KIS 응답이 지연되어 여러 번 재시도했지만 완료하지 못했어요."
                ) from exc
            except (HTTPException, ConnectionError) as exc:
                # A connection that dies while the body is being read raises
                # from `read()`, after `urlopen` has already returned. That is
                # neither an HTTPError nor a URLError, so it used to escape this
                # loop and reach the user as the raw repr of the exception:
                # "IncompleteRead(0 bytes read, 12106 more expected)".
                if attempt < max_attempts - 1:
                    self._sleep(1.0 * (attempt + 1))
                    continue
                raise KisApiError(
                    "KIS 응답이 중간에 끊겨 여러 번 재시도했지만 완료하지 못했어요."
                ) from exc
            except json.JSONDecodeError as exc:
                raise KisApiError("KIS API가 유효한 JSON을 반환하지 않았습니다.") from exc
        raise KisApiError("KIS API 요청을 완료하지 못했습니다.")

    def _wait_for_rate_limit(self) -> None:
        if self._use_shared_rate_limit:
            with _SHARED_RATE_LOCK:
                now = self._monotonic()
                next_request_at = _SHARED_NEXT_REQUEST_AT[self.settings.environment]
                wait_seconds = next_request_at - now
                if wait_seconds > 0:
                    self._sleep(wait_seconds)
                    now = self._monotonic()
                _SHARED_NEXT_REQUEST_AT[self.settings.environment] = (
                    max(now, next_request_at) + self._minimum_request_interval
                )
            return
        now = self._monotonic()
        wait_seconds = self._next_request_at - now
        if wait_seconds > 0:
            self._sleep(wait_seconds)
            now = self._monotonic()
        self._next_request_at = max(now, self._next_request_at) + self._minimum_request_interval
