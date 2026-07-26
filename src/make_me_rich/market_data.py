from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from make_me_rich.kis import KisApiError, KisClient


def add_market_context(client: KisClient, positions: list[dict[str, Any]]) -> None:
    for position in positions:
        if (
            float(position.get("hldg_qty") or 0) == 0
            and position.get("eligible_for_proposal") is not True
        ):
            continue
        if position.get("market") != "KRX":
            for _ in range(2):
                quote = client.get_overseas_quote(
                    position["market"], position["pdno"]
                )
                if quote.get("last") not in (None, ""):
                    break
            else:
                raise KisApiError(
                    f"{position['pdno']}의 현재가를 KIS에서 받지 못했습니다."
                )
            market_data = {
                "price": quote.get("last"),
                "previous_close": quote.get("base"),
                "change": quote.get("diff"),
                "change_rate": quote.get("rate"),
                "volume": quote.get("tvol"),
            }
        else:
            for _ in range(2):
                quote = client.get_domestic_quote(position["pdno"])
                if quote.get("stck_prpr") not in (None, ""):
                    break
            else:
                raise KisApiError(
                    f"{position['pdno']}의 현재가를 KIS에서 받지 못했습니다."
                )
            market_data = {
                "price": quote.get("stck_prpr"),
                "change": quote.get("prdy_vrss"),
                "change_rate": quote.get("prdy_ctrt"),
                "volume": quote.get("acml_vol"),
                "per": quote.get("per"),
                "pbr": quote.get("pbr"),
            }
        position["market_data"] = {
            "source": "KIS Open API",
            "source_url": "https://apiportal.koreainvestment.com/",
            "captured_at": datetime.now(timezone.utc).isoformat(),
            **market_data,
        }


def add_fx_valuation(
    positions: list[dict[str, Any]],
    research_context: dict[str, Any] | None,
    overseas_cash: list[dict[str, Any]] | None = None,
) -> None:
    rates = {}
    for item in overseas_cash or []:
        currency = str(item.get("currency") or "")
        try:
            value = Decimal(str(item.get("exchange_rate")))
        except (InvalidOperation, ValueError):
            continue
        if currency and value > 0:
            rates[currency] = (value, Decimal("1"), None)
    for item in (research_context or {}).get("items") or []:
        data = item.get("data") or {}
        if item.get("category") != "fx" or data.get("base_currency") != "KRW":
            continue
        currency = str(data.get("currency") or "")
        try:
            value = Decimal(str(data.get("value")))
            unit = Decimal(str(data.get("quote_unit")))
        except (InvalidOperation, ValueError):
            continue
        if currency and value > 0 and unit > 0:
            rates[currency] = (value, unit, item.get("source", {}).get("published_at"))

    for position in positions:
        currency = str(position.get("currency") or "")
        if currency == "KRW" or currency not in rates:
            continue
        market_data = position.get("market_data")
        if not isinstance(market_data, dict):
            continue
        try:
            local_price = Decimal(str(market_data.get("price")))
        except (InvalidOperation, ValueError):
            continue
        rate, unit, published_at = rates[currency]
        market_data.update(
            {
                "base_currency": "KRW",
                "base_price": format(local_price * rate / unit, "f"),
                "fx_rate": format(rate, "f"),
                "fx_quote_unit": int(unit),
                "fx_captured_at": published_at,
            }
        )
