from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from make_me_rich.kis import KisApiError, KisClient
from make_me_rich.market_data import add_fx_valuation, add_market_context


PAPER_OVERSEAS_MARKETS = (
    ("NASD", "USD"),
    ("NYSE", "USD"),
    ("AMEX", "USD"),
    ("SEHK", "HKD"),
    ("SHAA", "CNY"),
    ("SZAA", "CNY"),
    ("TKSE", "JPY"),
    ("HASE", "VND"),
    ("VNSE", "VND"),
)
LIVE_OVERSEAS_MARKETS = (
    ("NASD", "USD"),
    ("SEHK", "HKD"),
    ("SHAA", "CNY"),
    ("SZAA", "CNY"),
    ("TKSE", "JPY"),
    ("HASE", "VND"),
    ("VNSE", "VND"),
)
# An exchange settles in exactly one currency, so the exchange code is enough to
# recover it. KIS paper responses often omit the per-position currency code, and
# without it every downstream FX conversion silently produces zero.
OVERSEAS_MARKET_CURRENCIES = {
    exchange: currency
    for exchange, currency in (*PAPER_OVERSEAS_MARKETS, *LIVE_OVERSEAS_MARKETS)
}


def normalize_domestic_positions(
    positions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    return [
        {**position, "market": "KRX", "currency": "KRW", "scope": "domestic"}
        for position in positions
    ]


def normalize_overseas_positions(result: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "pdno": position.get("ovrs_pdno"),
            "prdt_name": position.get("ovrs_item_name") or position.get("ovrs_pdno"),
            "hldg_qty": position.get("ovrs_cblc_qty"),
            "pchs_avg_pric": position.get("pchs_avg_pric"),
            "prpr": position.get("now_pric2"),
            "evlu_amt": position.get("ovrs_stck_evlu_amt"),
            "evlu_pfls_amt": position.get("frcr_evlu_pfls_amt"),
            "evlu_pfls_rt": position.get("evlu_pfls_rt"),
            "market": result["exchange"],
            "currency": result["currency"],
            "scope": "overseas",
        }
        for position in result["positions"]
    ]


def normalize_overseas_cash(cash: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "currency": item.get("crcy_cd"),
            "name": item.get("crcy_cd_name") or item.get("crcy_cd"),
            "amount": item.get("frcr_dncl_amt_2") or "0",
            "krw_amount": item.get("frcr_evlu_amt2") or "0",
            "exchange_rate": item.get("frst_bltn_exrt") or "0",
        }
        for item in cash
        if item.get("crcy_cd")
        and (
            _nonzero(item.get("frcr_dncl_amt_2"))
            or _nonzero(item.get("frcr_evlu_amt2"))
        )
    ]


def normalize_overseas_exchange_rates(
    cash: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    return [
        {
            "currency": item.get("crcy_cd"),
            "exchange_rate": item.get("frst_bltn_exrt"),
        }
        for item in cash
        if item.get("crcy_cd") and _nonzero(item.get("frst_bltn_exrt"))
    ]


def _nonzero(value: object) -> bool:
    try:
        return Decimal(str(value or "0")) != 0
    except (InvalidOperation, ValueError):
        return False


def add_overseas_krw_values(
    positions: list[dict[str, Any]], present_positions: list[dict[str, Any]]
) -> None:
    for position in positions:
        if position.get("scope") != "overseas":
            continue
        symbol = str(position.get("pdno") or "")
        currency = str(position.get("currency") or "")
        matches = [
            item
            for item in present_positions
            if str(
                item.get("ovrs_pdno") or item.get("pdno") or item.get("std_pdno") or ""
            )
            == symbol
            and str(item.get("tr_crcy_cd") or item.get("crcy_cd") or currency)
            == currency
        ]
        if len(matches) == 1 and _nonzero(matches[0].get("frcr_evlu_amt2")):
            position["krw_evaluation_amount"] = matches[0]["frcr_evlu_amt2"]


def overseas_markets_for_positions(
    positions: list[dict[str, Any]],
    fallback: tuple[tuple[str, str], ...],
) -> tuple[tuple[str, str], ...]:
    markets = set()
    for position in positions:
        exchange = str(position.get("ovrs_excg_cd") or "").upper()
        currency = str(
            position.get("tr_crcy_cd") or position.get("crcy_cd") or ""
        ).upper()
        if not currency:
            # Paper responses routinely omit the currency; derive it from the
            # exchange rather than propagating "" into every normalized position.
            currency = OVERSEAS_MARKET_CURRENCIES.get(exchange, "")
        markets.add((exchange, currency))
    markets.discard(("", ""))
    return tuple(sorted(markets)) if markets else (fallback if positions else ())


def collect_account_snapshot(client: KisClient, environment: str) -> dict[str, Any]:
    domestic = client.get_domestic_balance()
    positions = normalize_domestic_positions(domestic["positions"])
    overseas_present = client.get_overseas_present_balance()
    fallback = PAPER_OVERSEAS_MARKETS if environment == "paper" else LIVE_OVERSEAS_MARKETS
    markets = overseas_markets_for_positions(overseas_present["positions"], fallback)

    reported_exchanges = {
        str(position.get("ovrs_pdno") or "").upper(): str(
            position.get("ovrs_excg_cd") or ""
        ).upper()
        for position in overseas_present["positions"]
        if position.get("ovrs_pdno")
    }
    seen_symbols: set[str] = set()
    for exchange, currency in markets:
        overseas = client.get_overseas_balance(exchange, currency)
        for position in normalize_overseas_positions(overseas):
            symbol = str(position.get("pdno") or "").upper()
            if not symbol:
                continue
            # KIS returns the same US holding under more than one exchange
            # query, so without this a position is counted once per market.
            # Trust the exchange the present-balance reported for the symbol.
            expected = reported_exchanges.get(symbol)
            if expected and expected != str(position.get("market") or "").upper():
                continue
            if symbol in seen_symbols:
                continue
            seen_symbols.add(symbol)
            positions.append(position)

    add_overseas_krw_values(positions, overseas_present["positions"])
    return {
        "positions": positions,
        "summary": domestic["summary"],
        "overseas_summary": overseas_present["summary"],
        "overseas_cash": normalize_overseas_cash(overseas_present["cash"]),
        "overseas_exchange_rates": normalize_overseas_exchange_rates(
            overseas_present["cash"]
        ),
    }


def enrich_snapshot_valuation(
    client: KisClient,
    balance: dict[str, Any],
    research_context: dict[str, Any] | None,
) -> None:
    """Attach live quotes and a KRW valuation to a freshly read balance.

    Without this an overseas holding is stored with no price and no FX rate, so
    it contributes nothing to the account total: snapshots written by the
    monitor valued four overseas holdings at zero and reported the account 23%
    smaller than it was, which moved every weight the planner works from.

    Quote or FX failures are tolerated — a snapshot missing a valuation is still
    worth storing, and the dashboard reports the gap rather than pretending the
    holding is worth zero. One at a time, because the quote loop raises on the
    first symbol it cannot read: catching that for the whole batch cost every
    holding after the bad one its price too, which is the same zero-valuation
    the paragraph above describes.
    """
    positions = balance.get("positions") or []
    for position in positions:
        try:
            add_market_context(client, [position])
        except KisApiError:
            continue
    add_fx_valuation(
        positions,
        research_context,
        balance.get("overseas_exchange_rates") or balance.get("overseas_cash") or [],
    )
