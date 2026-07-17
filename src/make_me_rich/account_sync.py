from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from make_me_rich.kis import KisClient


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
        if len(matches) == 1 and matches[0].get("frcr_evlu_amt2") not in (None, ""):
            position["krw_evaluation_amount"] = matches[0]["frcr_evlu_amt2"]


def overseas_markets_for_positions(
    positions: list[dict[str, Any]],
    fallback: tuple[tuple[str, str], ...],
) -> tuple[tuple[str, str], ...]:
    markets = {
        (
            str(position.get("ovrs_excg_cd") or "").upper(),
            str(position.get("tr_crcy_cd") or position.get("crcy_cd") or "").upper(),
        )
        for position in positions
    }
    markets.discard(("", ""))
    return tuple(sorted(markets)) if markets else (fallback if positions else ())


def collect_account_snapshot(client: KisClient, environment: str) -> dict[str, Any]:
    domestic = client.get_domestic_balance()
    positions = normalize_domestic_positions(domestic["positions"])
    overseas_present = client.get_overseas_present_balance()
    fallback = PAPER_OVERSEAS_MARKETS if environment == "paper" else LIVE_OVERSEAS_MARKETS
    markets = overseas_markets_for_positions(overseas_present["positions"], fallback)

    for exchange, currency in markets:
        overseas = client.get_overseas_balance(exchange, currency)
        positions.extend(normalize_overseas_positions(overseas))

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
