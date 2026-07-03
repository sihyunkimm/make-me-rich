from __future__ import annotations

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


def collect_account_snapshot(client: KisClient, environment: str) -> dict[str, Any]:
    domestic = client.get_domestic_balance()
    positions = normalize_domestic_positions(domestic["positions"])
    markets = PAPER_OVERSEAS_MARKETS if environment == "paper" else LIVE_OVERSEAS_MARKETS

    for exchange, currency in markets:
        overseas = client.get_overseas_balance(exchange, currency)
        positions.extend(normalize_overseas_positions(overseas))

    overseas_present = client.get_overseas_present_balance()
    return {
        "positions": positions,
        "summary": domestic["summary"],
        "overseas_summary": overseas_present["summary"],
    }
