from __future__ import annotations

import math
import tomllib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class RiskPolicyError(ValueError):
    pass


@dataclass(frozen=True)
class RiskViolation:
    code: str
    message: str


@dataclass(frozen=True)
class RiskPolicy:
    max_position_weight: float
    max_country_weight: float
    max_currency_weight: float
    min_cash_weight: float
    max_orders_per_trading_day: int
    max_daily_turnover: float
    allow_market_orders: bool
    require_fresh_quote: bool
    max_quote_age_minutes: int
    require_source_attribution: bool
    allow_ai_policy_changes: bool

    @classmethod
    def from_toml(cls, path: Path) -> "RiskPolicy":
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            if data.get("version") != 1:
                raise RiskPolicyError("지원하지 않는 리스크 정책 버전입니다.")
            portfolio = data["portfolio"]
            trading = data["trading"]
            automation = data["automation"]

            def ratio(section: dict[str, Any], key: str) -> float:
                value = section[key]
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise RiskPolicyError(f"{key}는 숫자여야 합니다.")
                return float(value)

            def integer(section: dict[str, Any], key: str) -> int:
                value = section[key]
                if isinstance(value, bool) or not isinstance(value, int):
                    raise RiskPolicyError(f"{key}는 정수여야 합니다.")
                return value

            def boolean(section: dict[str, Any], key: str) -> bool:
                value = section[key]
                if not isinstance(value, bool):
                    raise RiskPolicyError(f"{key}는 true 또는 false여야 합니다.")
                return value

            policy = cls(
                max_position_weight=ratio(portfolio, "max_position_weight"),
                max_country_weight=ratio(portfolio, "max_country_weight"),
                max_currency_weight=ratio(portfolio, "max_currency_weight"),
                min_cash_weight=ratio(portfolio, "min_cash_weight"),
                max_orders_per_trading_day=integer(trading, "max_orders_per_trading_day"),
                max_daily_turnover=ratio(trading, "max_daily_turnover"),
                allow_market_orders=boolean(trading, "allow_market_orders"),
                require_fresh_quote=boolean(trading, "require_fresh_quote"),
                max_quote_age_minutes=integer(trading, "max_quote_age_minutes"),
                require_source_attribution=boolean(automation, "require_source_attribution"),
                allow_ai_policy_changes=boolean(automation, "allow_ai_policy_changes"),
            )
        except (FileNotFoundError, KeyError, TypeError, ValueError, tomllib.TOMLDecodeError) as exc:
            raise RiskPolicyError(f"리스크 정책 파일을 읽을 수 없습니다: {path}") from exc
        policy.validate()
        return policy

    def validate(self) -> None:
        ratios = (
            self.max_position_weight,
            self.max_country_weight,
            self.max_currency_weight,
            self.min_cash_weight,
            self.max_daily_turnover,
        )
        if any(not 0 <= value <= 1 for value in ratios):
            raise RiskPolicyError("리스크 정책의 비율 값은 0과 1 사이여야 합니다.")
        if self.max_orders_per_trading_day < 0 or self.max_quote_age_minutes < 1:
            raise RiskPolicyError("주문 횟수와 시세 허용 시간 정책이 올바르지 않습니다.")


#: A weight is a sum of per-symbol quotients, so a plan built to land exactly on
#: a limit overshoots it in the last bits: ten holdings of 7% add up to
#: 0.7000000000000002. Without this the limit the user set could never be used
#: in full - every plan that reached it was refused.
_WEIGHT_TOLERANCE = 1e-9


class RiskEngine:
    def __init__(self, policy: RiskPolicy) -> None:
        self.policy = policy

    def evaluate(self, plan: dict[str, Any]) -> list[RiskViolation]:
        violations = self.evaluate_proposal(plan)
        order_count = self._number(plan, "order_count")
        if order_count > self.policy.max_orders_per_trading_day:
            violations.append(RiskViolation(
                "max_orders",
                "거래일 최대 주문 횟수를 초과합니다. "
                f"(예상 {order_count:g}건, 한도 {self.policy.max_orders_per_trading_day}건)",
            ))
        turnover = self._number(plan, "turnover")
        if turnover > self.policy.max_daily_turnover:
            violations.append(RiskViolation(
                "max_turnover",
                "거래일 최대 회전율을 초과합니다. "
                f"(예상 {turnover:.2%}, 한도 {self.policy.max_daily_turnover:.2%}; "
                "회전율 = (당일 제출 주문금액 + 이번 계획 주문금액) ÷ 총자산)",
            ))
        if not self.policy.allow_market_orders and plan.get("contains_market_order") is True:
            violations.append(RiskViolation("market_order", "시장가 주문은 허용되지 않습니다."))
        if not self.policy.allow_ai_policy_changes and plan.get("ai_policy_changed") is True:
            violations.append(RiskViolation("ai_policy_change", "AI는 리스크 정책을 변경할 수 없습니다."))
        return violations

    def evaluate_proposal(self, plan: dict[str, Any]) -> list[RiskViolation]:
        allocations = plan.get("allocations")
        if not isinstance(allocations, list) or any(not isinstance(item, dict) for item in allocations):
            raise RiskPolicyError("리스크 계획 allocations는 객체 배열이어야 합니다.")

        violations: list[RiskViolation] = []
        country_weights: dict[str, float] = {}
        currency_weights: dict[str, float] = {}
        allocation_total = 0.0

        for allocation in allocations:
            symbol = str(allocation.get("symbol") or "-")
            weight = self._number(allocation, "target_weight")
            if weight < 0:
                raise RiskPolicyError(f"{symbol}의 target_weight는 0 이상이어야 합니다.")
            allocation_total += weight
            if weight > self.policy.max_position_weight:
                violations.append(
                    RiskViolation("max_position_weight", f"{symbol} 목표 비중 {weight:.2%}가 한도를 초과합니다.")
                )

            country = str(allocation.get("country") or "UNKNOWN")
            currency = str(allocation.get("currency") or "UNKNOWN")
            country_weights[country] = country_weights.get(country, 0) + weight
            currency_weights[currency] = currency_weights.get(currency, 0) + weight

            if self.policy.require_fresh_quote:
                quote_age = self._number(allocation, "quote_age_minutes")
                if quote_age > self.policy.max_quote_age_minutes:
                    violations.append(
                        RiskViolation("stale_quote", f"{symbol} 시세가 {quote_age:.1f}분 전 데이터입니다.")
                    )

        cash_weight = self._number(plan, "cash_weight")
        if not 0 <= cash_weight <= 1:
            violations.append(
                RiskViolation(
                    "cash_weight_range",
                    "목표 수량의 평가금액이 계좌 총자산을 초과합니다.",
                )
            )
        # Plans stored before the account was modelled per currency have no
        # foreign balance recorded, and an account holding none never will.
        foreign_cash_weight = (
            self._number(plan, "foreign_cash_weight")
            if plan.get("foreign_cash_weight") is not None
            else 0.0
        )
        accounted = allocation_total + cash_weight + foreign_cash_weight
        if not math.isclose(accounted, 1.0, abs_tol=0.0001):
            violations.append(RiskViolation("allocation_total", "목표 비중과 현금 비중의 합이 100%가 아닙니다."))
        if cash_weight < self.policy.min_cash_weight:
            violations.append(RiskViolation("min_cash_weight", "목표 현금 비중이 최소 한도보다 낮습니다."))

        self._check_group_limits(country_weights, self.policy.max_country_weight, "max_country_weight", violations)
        self._check_group_limits(currency_weights, self.policy.max_currency_weight, "max_currency_weight", violations)

        if self.policy.require_source_attribution and plan.get("all_sources_attributed") is not True:
            violations.append(RiskViolation("source_attribution", "출처가 없는 판단이 포함되어 있습니다."))
        return violations

    @staticmethod
    def _number(values: dict[str, Any], key: str) -> float:
        value = values.get(key)
        if isinstance(value, bool):
            raise RiskPolicyError(f"{key} 값이 숫자가 아닙니다.")
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise RiskPolicyError(f"{key} 값이 숫자가 아닙니다.") from exc

    @staticmethod
    def _check_group_limits(
        weights: dict[str, float],
        limit: float,
        code: str,
        violations: list[RiskViolation],
    ) -> None:
        for name, weight in weights.items():
            if weight > limit + _WEIGHT_TOLERANCE:
                violations.append(RiskViolation(code, f"{name} 비중 {weight:.2%}가 한도를 초과합니다."))


#: KRX-listed funds are named after their sponsor's brand, not with the word
#: "ETF", so a name test looking for that word read every one of them as an
#: individual stock and sorted them into the wrong bucket. Sponsors rename
#: these: KBSTAR became RISE, ARIRANG became PLUS, KINDEX became ACE and KOSEF
#: became KIWOOM, and the retired names stay listed because an old holding can
#: still carry one.
_KRX_FUND_BRANDS = (
    "kodex",
    "tiger",
    "kbstar",
    "arirang",
    "kindex",
    "hanaro",
    "kosef",
    "kiwoom",
    "ace ",
    "sol ",
    "rise ",
    "plus ",
    "timefolio",
    "히어로즈",
)


def _is_fund(name: str) -> bool:
    """Whether a product name belongs to a fund rather than a single company."""
    lowered = str(name or "").strip().lower()
    return "etf" in lowered or lowered.startswith(_KRX_FUND_BRANDS)


MARKET_COUNTRIES = {
    "KRX": "KR",
    "NASD": "US",
    "NYSE": "US",
    "AMEX": "US",
    "SEHK": "HK",
    "SHAA": "CN",
    "SZAA": "CN",
    "TKSE": "JP",
    "HASE": "VN",
    "VNSE": "VN",
}

#: What a fund's name says it holds. A won-denominated KRX fund tracking the
#: S&P 500 carries American market risk, not Korean, so reading its country off
#: the exchange it trades on made every holding in this account KR - which left
#: 국가 비중 한도 enforcing nothing and made a country request unsatisfiable.
#: A single company is different: it belongs to the market it is listed on, and
#: its name is a name, so only funds are read this way.
_FUND_COUNTRY_MARKERS = (
    (("미국", "s&p", "나스닥", "nasdaq", "다우존스", "dow jones"), "US"),
    (("중국", "차이나", "china", "csi", "항셍", "hang seng"), "CN"),
    (("일본", "japan", "니케이", "nikkei", "topix"), "JP"),
    (("유로", "유럽", "europe", "stoxx"), "EU"),
    (("인도", "india", "nifty"), "IN"),
    (("베트남", "vietnam"), "VN"),
)


def instrument_country(position: dict[str, Any]) -> str:
    """Which country's market a holding is exposed to.

    Named after no marker - a domestic index, a 국고채, a commodity - a fund
    falls back to its exchange like any single company does.
    """
    name = str(position.get("prdt_name") or "")
    if _is_fund(name):
        lowered = name.lower()
        for markers, country in _FUND_COUNTRY_MARKERS:
            if any(marker in lowered for marker in markers):
                return country
    return MARKET_COUNTRIES.get(str(position.get("market") or "").upper(), "UNKNOWN")



def project_account_after_plan(
    snapshot: dict[str, Any],
    allocations: list[dict[str, Any]] | None,
) -> dict[str, float]:
    """Where the account lands if every target quantity is reached.

    A KRX order settles from the 원화 예수금. An overseas order in the paper
    environment is funded by the broker's own per-currency buying power, so it
    adds an asset without drawing on that deposit: across the seven fills in
    this account's history the KRW cash line moved exactly once, for the one
    domestic buy, and never for the six overseas ones.

    So a purchase does not simply convert cash into holdings. Domestic buying
    lowers the deposit at constant total assets; overseas buying raises total
    assets at a constant deposit. Both move the cash weight, in different
    directions, and `1 - invested` describes neither.

    Cash weight here is the 원화 예수금 over total assets. Foreign currency
    balances are assets, not the cash a domestic order can spend.
    """
    positions = {
        str(position.get("pdno") or ""): position
        for position in snapshot.get("positions") or []
    }
    total_value = _decimal_or_zero(snapshot.get("total_evaluation_amount"))
    overseas_cash = sum(
        _decimal_or_zero(item.get("krw_amount"))
        for item in snapshot.get("overseas_currencies") or []
    )
    if snapshot.get("cash_evaluation_amount") is not None:
        total_cash = _decimal_or_zero(snapshot.get("cash_evaluation_amount"))
    else:
        # Same derivation the store uses when the broker does not report a cash
        # line: whatever the account is worth beyond what it holds.
        total_cash = total_value - sum(
            (_krw_unit_price(position) or 0.0)
            * float(position.get("hldg_qty") or 0)
            for position in positions.values()
        )
    krw_cash = max(0.0, total_cash - overseas_cash)
    domestic_spend = 0.0
    overseas_spend = 0.0
    for allocation in allocations or []:
        if not isinstance(allocation, dict):
            continue
        position = positions.get(str(allocation.get("symbol") or ""))
        if position is None:
            continue
        price = _krw_unit_price(position)
        if price is None:
            continue
        try:
            change = int(allocation.get("target_quantity") or 0) - int(
                float(position.get("hldg_qty") or 0)
            )
        except (TypeError, ValueError):
            continue
        if str(position.get("market") or "") == "KRX":
            domestic_spend += change * price
        else:
            overseas_spend += change * price

    projected_cash = krw_cash - domestic_spend
    projected_total = total_value + overseas_spend
    return {
        "krw_cash": projected_cash,
        "total_value": projected_total,
        "cash_weight": (
            projected_cash / projected_total if projected_total > 0 else 0.0
        ),
    }


def _decimal_or_zero(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _krw_unit_price(position: dict[str, Any]) -> float | None:
    market_data = position.get("market_data") or {}
    raw = (
        market_data.get("price")
        if str(position.get("currency") or "KRW") == "KRW"
        else market_data.get("base_price")
    )
    try:
        price = float(raw or 0)
    except (TypeError, ValueError):
        return None
    return price if price > 0 else None


def build_proposal_risk_plan(
    snapshot: dict[str, Any],
    proposal: dict[str, Any],
    now: datetime | None = None,
) -> dict[str, Any]:
    current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    positions = {
        str(position.get("pdno")): position
        for position in snapshot.get("positions") or []
    }
    try:
        total_value = float(snapshot.get("total_evaluation_amount") or 0)
    except (TypeError, ValueError) as exc:
        raise RiskPolicyError("총 평가금액이 숫자가 아닙니다.") from exc
    if total_value <= 0:
        raise RiskPolicyError("총 평가금액이 0보다 커야 목표 수량을 평가할 수 있습니다.")
    projected = project_account_after_plan(
        snapshot, proposal.get("allocations") or []
    )
    weight_basis = projected["total_value"] or total_value
    allocations = []
    allocation_total = 0.0
    for proposed in proposal.get("allocations") or []:
        symbol = str(proposed.get("symbol") or "")
        position = positions.get(symbol)
        if not position:
            raise RiskPolicyError(f"제안 종목을 계좌에서 찾을 수 없습니다: {symbol or '-'}")
        quote_age = _quote_age_minutes(position, current_time)
        market_data = position.get("market_data") or {}
        raw_base_price = (
            market_data.get("price")
            if str(position.get("currency") or "KRW") == "KRW"
            else market_data.get("base_price")
        )
        try:
            base_price = float(raw_base_price)
        except (TypeError, ValueError) as exc:
            raise RiskPolicyError(
                f"{symbol}의 원화 환산 주당 가격이 없습니다."
            ) from exc
        if base_price <= 0:
            raise RiskPolicyError(
                f"{symbol}의 원화 환산 주당 가격이 0보다 커야 합니다."
            )
        target_quantity = proposed.get("target_quantity")
        if (
            isinstance(target_quantity, bool)
            or not isinstance(target_quantity, int)
            or target_quantity < 0
        ):
            raise RiskPolicyError(f"{symbol}의 목표 수량이 올바르지 않습니다.")
        target_weight = base_price * target_quantity / weight_basis
        allocation_total += target_weight
        allocations.append(
            {
                "symbol": symbol,
                "country": instrument_country(position),
                "currency": str(position.get("currency") or "UNKNOWN"),
                "target_weight": target_weight,
                "target_quantity": target_quantity,
                "max_price_deviation_rate": proposed.get(
                    "max_price_deviation_rate"
                ),
                "quote_age_minutes": quote_age,
            }
        )
    foreign_cash = sum(
        _decimal_or_zero(item.get("krw_amount"))
        for item in snapshot.get("overseas_currencies") or []
    )
    return {
        "evaluation_scope": "proposal",
        "allocations": allocations,
        "cash_weight": projected["cash_weight"],
        "foreign_cash_weight": foreign_cash / weight_basis if weight_basis else 0.0,
        "projected_total_value": projected["total_value"],
        "projected_krw_cash": projected["krw_cash"],
        "all_sources_attributed": all(
            bool(item.get("source_urls")) for item in proposal.get("allocations") or []
        ),
    }


def _quote_age_minutes(position: dict[str, Any], now: datetime) -> float:
    try:
        captured_at = datetime.fromisoformat(
            str(position["market_data"]["captured_at"])
        ).astimezone(timezone.utc)
    except (KeyError, TypeError, ValueError):
        return float(10**9)
    return max(0.0, (now - captured_at).total_seconds() / 60)
