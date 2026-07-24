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
        if not math.isclose(allocation_total + cash_weight, 1.0, abs_tol=0.0001):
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
            if weight > limit:
                violations.append(RiskViolation(code, f"{name} 비중 {weight:.2%}가 한도를 초과합니다."))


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
    allocations = []
    allocation_total = 0.0
    for proposed in proposal.get("allocations") or []:
        symbol = str(proposed.get("symbol") or "")
        position = positions.get(symbol)
        if not position:
            raise RiskPolicyError(f"제안 종목을 계좌에서 찾을 수 없습니다: {symbol or '-'}")
        market = str(position.get("market") or "UNKNOWN")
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
        target_weight = base_price * target_quantity / total_value
        allocation_total += target_weight
        allocations.append(
            {
                "symbol": symbol,
                "country": MARKET_COUNTRIES.get(market, "UNKNOWN"),
                "currency": str(position.get("currency") or "UNKNOWN"),
                "target_weight": target_weight,
                "target_quantity": target_quantity,
                "max_price_deviation_rate": proposed.get(
                    "max_price_deviation_rate"
                ),
                "quote_age_minutes": quote_age,
            }
        )
    return {
        "evaluation_scope": "proposal",
        "allocations": allocations,
        "cash_weight": 1.0 - allocation_total,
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
