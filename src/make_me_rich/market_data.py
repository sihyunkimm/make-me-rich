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
            broker_name = str(quote.get("hts_kor_isnm") or "").strip()
            if broker_name:
                # The order the user approves is labelled from `prdt_name`, and
                # a candidate carries the name written into the config, not the
                # one its code actually resolves to at the broker. A mistyped
                # code would be approved under the name it was meant to be.
                #
                # The paper quote omits this field entirely; `add_price_trend`
                # reads the same name off the daily-chart response, which does
                # carry it in both environments.
                market_data["broker_name"] = broker_name
                position["prdt_name"] = broker_name
        position["market_data"] = {
            "source": "KIS Open API",
            "source_url": "https://apiportal.koreainvestment.com/",
            "captured_at": datetime.now(timezone.utc).isoformat(),
            **market_data,
        }


#: Look-backs the AI sees, in trading days.
TREND_WINDOWS = (5, 20)
#: Below this many closes a "range" says nothing, so no trend is reported.
MINIMUM_TREND_DAYS = 5


def _trend_from_closes(
    closes: list[str], latest_price: str | None = None
) -> dict[str, Any]:
    """Percent change over each look-back, plus where price sits in its range.

    A single day's move is mostly noise for a daily rebalance, so the model gets
    multi-day returns and a 0-1 position within the recent range instead. Windows
    without enough history are simply omitted rather than guessed at.
    """
    if not isinstance(closes, (list, tuple)):
        return {}
    if latest_price is not None:
        # The newest bar is the one every look-back is measured from, and it
        # keeps moving while the session is open. The live quote is that same
        # number, only current - which is also what leaves the rest of the
        # series settled enough to be worth caching for the day.
        closes = [latest_price, *closes[1:]]
    values: list[Decimal] = []
    for close in closes:
        try:
            price = Decimal(str(close))
        except (InvalidOperation, ValueError, TypeError):
            break
        if price <= 0:
            # Skipping a bad row would shift every look-back by one day and
            # report a window that is not the one it claims to be. Stop instead.
            break
        values.append(price)
    if len(values) < MINIMUM_TREND_DAYS:
        return {}

    latest = values[0]
    trend: dict[str, Any] = {}
    for window in TREND_WINDOWS:
        if len(values) <= window:
            continue
        past = values[window]
        trend[f"change_rate_{window}d"] = format(
            (latest - past) / past * 100, ".2f"
        )
    window = min(max(TREND_WINDOWS), len(values))
    recent = values[:window]
    high, low = max(recent), min(recent)
    if high > low:
        trend["range_position"] = format((latest - low) / (high - low), ".2f")
        trend["range_days"] = window
    return trend


#: What add_price_trend attaches. Daily figures, so they stay true for the rest
#: of a planning run even when the live quote is fetched again.
TREND_FIELDS = ("change_rate_5d", "change_rate_20d", "range_position", "range_days")
#: What a refreshed quote must not lose along with the trend. The broker's own
#: name for the code is the record that the code resolves to the product the
#: plan is labelled with, and it is stored in the snapshot as that evidence -
#: so losing it on the symbols the model just chose loses it on exactly the
#: ones that become orders.
CARRIED_FIELDS = (*TREND_FIELDS, "broker_name")


def carry_price_trend(
    previous: dict[str, Any] | None, market_data: dict[str, Any] | None
) -> None:
    """Move what a refresh cannot recompute onto a freshly fetched quote.

    Refreshing a quote replaces the whole `market_data` dict, which silently
    dropped the trend for exactly the symbols under discussion and left the
    retry analyses blinder than the first one. Re-reading daily history per
    retry would cost a KIS call per symbol for figures that cannot have changed,
    so carry the old values across instead.
    """
    if not isinstance(previous, dict) or not isinstance(market_data, dict):
        return
    for field in CARRIED_FIELDS:
        value = previous.get(field)
        if value not in (None, "") and market_data.get(field) in (None, ""):
            market_data[field] = value


def add_price_trend(client: KisClient, positions: list[dict[str, Any]]) -> None:
    """Attach recent price trend to positions that already carry a quote.

    Purely additive: a symbol whose history cannot be read keeps its quote and
    is still proposable, because a missing trend is not a reason to drop a
    holding from the plan.
    """
    for position in positions:
        market_data = position.get("market_data")
        if not isinstance(market_data, dict) or market_data.get("price") in (None, ""):
            continue
        symbol = str(position.get("pdno") or "")
        market = str(position.get("market") or "")
        if not symbol or not market:
            continue
        try:
            broker_name, closes = (
                client.get_domestic_daily_chart(symbol)
                if market == "KRX"
                else ("", client.get_overseas_daily_closes(market, symbol))
            )
        except KisApiError:
            continue
        if broker_name:
            # This request is made for every quoted symbol anyway, and unlike
            # the quote it names the product in the paper environment too. The
            # name is not decoration: it decides fund-or-company and country,
            # and it is what the user approves the order under. A candidate
            # left unquoted keeps the name its config gave it.
            market_data["broker_name"] = broker_name
            position["prdt_name"] = broker_name
        trend = _trend_from_closes(closes, market_data["price"])
        if trend:
            market_data.update(trend)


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
        base_price = local_price * rate / unit
        market_data.update(
            {
                "base_currency": "KRW",
                "base_price": format(base_price, "f"),
                "fx_rate": format(rate, "f"),
                "fx_quote_unit": int(unit),
                "fx_captured_at": published_at,
            }
        )
        _fill_krw_evaluation(position, base_price)


def _fill_krw_evaluation(position: dict[str, Any], base_price: Decimal) -> None:
    """Derive a KRW valuation for a held position when the broker omits one.

    KIS paper responses report `frcr_evlu_amt2` as 0 for overseas holdings, which
    would otherwise erase them from the account total and the allocation chart.
    A value already supplied by the broker always wins.
    """
    try:
        if Decimal(str(position.get("krw_evaluation_amount") or "0")) > 0:
            return
        quantity = Decimal(str(position.get("hldg_qty") or "0"))
    except (InvalidOperation, ValueError):
        return
    if quantity <= 0:
        return
    position["krw_evaluation_amount"] = format(base_price * quantity, "f")
    position["krw_evaluation_source"] = "derived_from_fx_rate"
