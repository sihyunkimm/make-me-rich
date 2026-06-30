from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any

from make_me_rich.config import ConfigError, KisSettings
from make_me_rich.dashboard import serve_dashboard
from make_me_rich.kis import KisApiError, KisClient
from make_me_rich.storage import SnapshotStore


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


def _number(value: Any) -> str:
    try:
        return f"{int(float(str(value))):,}"
    except (TypeError, ValueError):
        return str(value or "0")


def _print_balance(result: dict[str, Any]) -> None:
    positions = [item for item in result["positions"] if float(item.get("hldg_qty") or 0) != 0]
    print(f"KIS 연결 성공: 국내 보유 종목 {len(positions)}개")
    for item in positions:
        print(
            f"- {item.get('prdt_name') or item.get('pdno')} "
            f"({_number(item.get('hldg_qty'))}주, 평가금액 {_number(item.get('evlu_amt'))}원)"
        )

    if result["summary"]:
        summary = result["summary"][0]
        print(f"총 평가금액: {_number(summary.get('tot_evlu_amt'))}원")
        print(f"평가손익 합계: {_number(summary.get('evlu_pfls_smtl_amt'))}원")


def _print_overseas_balance(result: dict[str, Any]) -> None:
    positions = [
        item for item in result["positions"] if float(item.get("ovrs_cblc_qty") or 0) != 0
    ]
    currency = result["currency"]
    print(f"KIS 해외 잔고 조회 성공: {result['exchange']} 보유 종목 {len(positions)}개")
    for item in positions:
        symbol = item.get("ovrs_item_name") or item.get("ovrs_pdno") or "-"
        print(
            f"- {symbol} ({_number(item.get('ovrs_cblc_qty'))}주, "
            f"평가금액 {_number(item.get('ovrs_stck_evlu_amt'))} {currency})"
        )


def _normalize_domestic_positions(positions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {**position, "market": "KRX", "currency": "KRW", "scope": "domestic"}
        for position in positions
    ]


def _normalize_overseas_positions(result: dict[str, Any]) -> list[dict[str, Any]]:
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


def _collect_snapshot(client: KisClient, environment: str) -> dict[str, Any]:
    domestic = client.get_domestic_balance()
    positions = _normalize_domestic_positions(domestic["positions"])
    markets = PAPER_OVERSEAS_MARKETS if environment == "paper" else LIVE_OVERSEAS_MARKETS

    for exchange, currency in markets:
        time.sleep(1)
        overseas = client.get_overseas_balance(exchange, currency)
        positions.extend(_normalize_overseas_positions(overseas))

    return {"positions": positions, "summary": domestic["summary"]}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="KIS 읽기 전용 계좌 관리 도구")
    parser.add_argument(
        "command",
        choices=("token", "balance", "overseas-balance", "snapshot", "serve"),
        nargs="?",
        default="balance",
    )
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--db", type=Path, default=Path("data/make-me-rich.db"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--exchange", default="NASD", help="KIS 해외거래소 코드")
    parser.add_argument("--currency", default="USD", help="거래 통화 코드")
    parser.add_argument("--force-refresh", action="store_true", help="캐시를 무시하고 토큰 재발급")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "serve":
            serve_dashboard(args.db, args.host, args.port)
            return 0

        settings = KisSettings.from_env(args.env_file)
        client = KisClient(settings)
        if args.command == "token":
            client.get_access_token(force_refresh=args.force_refresh)
            print(f"KIS 토큰 확인 성공 ({settings.environment})")
            return 0

        if args.command == "overseas-balance":
            _print_overseas_balance(
                client.get_overseas_balance(args.exchange, args.currency)
            )
            return 0

        if args.command == "snapshot":
            balance = _collect_snapshot(client, settings.environment)
            snapshot_id = SnapshotStore(args.db).save_balance(balance, settings.environment)
            print(f"스냅샷 저장 완료: #{snapshot_id}")
            return 0

        balance = client.get_domestic_balance()
        _print_balance(balance)
        return 0
    except (ConfigError, KisApiError) as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 1
