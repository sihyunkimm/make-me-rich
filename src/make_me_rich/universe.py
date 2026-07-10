from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any


class UniverseError(ValueError):
    pass


SUPPORTED_MARKETS = {
    "KRX": "KRW",
    "NASD": "USD",
    "NYSE": "USD",
    "AMEX": "USD",
    "SEHK": "HKD",
    "SHAA": "CNY",
    "SZAA": "CNY",
    "TKSE": "JPY",
    "HASE": "VND",
    "VNSE": "VND",
}

DEFAULT_INSTRUMENTS = [
    {"symbol": "005930", "name": "삼성전자", "market": "KRX", "currency": "KRW"},
    {"symbol": "000660", "name": "SK하이닉스", "market": "KRX", "currency": "KRW"},
    {"symbol": "035420", "name": "NAVER", "market": "KRX", "currency": "KRW"},
    {"symbol": "005380", "name": "현대차", "market": "KRX", "currency": "KRW"},
    {"symbol": "AAPL", "name": "Apple", "market": "NASD", "currency": "USD"},
    {"symbol": "MSFT", "name": "Microsoft", "market": "NASD", "currency": "USD"},
    {"symbol": "NVDA", "name": "NVIDIA", "market": "NASD", "currency": "USD"},
    {"symbol": "AMZN", "name": "Amazon", "market": "NASD", "currency": "USD"},
    {"symbol": "GOOGL", "name": "Alphabet", "market": "NASD", "currency": "USD"},
]


def load_universe(path: Path) -> list[dict[str, str]]:
    if not path.exists() and path == Path("config/universe.toml"):
        return [dict(instrument) for instrument in DEFAULT_INSTRUMENTS]
    try:
        config = tomllib.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, tomllib.TOMLDecodeError) as exc:
        raise UniverseError(f"투자 후보군 설정을 읽을 수 없습니다: {path}") from exc
    if config.get("version") != 1:
        raise UniverseError("지원하지 않는 투자 후보군 설정 버전입니다.")
    raw_instruments = config.get("instruments")
    if not isinstance(raw_instruments, list) or not raw_instruments:
        raise UniverseError("투자 후보군 instruments는 비어 있지 않은 배열이어야 합니다.")

    instruments = []
    symbols: set[str] = set()
    for index, raw in enumerate(raw_instruments):
        if not isinstance(raw, dict):
            raise UniverseError(f"instruments[{index}]는 객체여야 합니다.")
        symbol = _required_string(raw, "symbol", index).upper()
        name = _required_string(raw, "name", index)
        market = _required_string(raw, "market", index).upper()
        currency = _required_string(raw, "currency", index).upper()
        if market not in SUPPORTED_MARKETS:
            raise UniverseError(f"지원하지 않는 후보 시장입니다: {market}")
        if currency != SUPPORTED_MARKETS[market]:
            raise UniverseError(f"{symbol} 통화가 {market} 시장과 일치하지 않습니다.")
        if symbol in symbols:
            raise UniverseError(f"투자 후보군에 종목이 중복됐습니다: {symbol}")
        symbols.add(symbol)
        instruments.append(
            {"symbol": symbol, "name": name, "market": market, "currency": currency}
        )
    return instruments


def add_universe_candidates(
    positions: list[dict[str, Any]],
    instruments: list[dict[str, str]],
) -> None:
    existing = {str(position.get("pdno") or "") for position in positions}
    for instrument in instruments:
        symbol = instrument["symbol"]
        if symbol in existing:
            for position in positions:
                if str(position.get("pdno") or "") == symbol:
                    position["eligible_for_proposal"] = True
            continue
        positions.append(
            {
                "pdno": symbol,
                "prdt_name": instrument["name"],
                "hldg_qty": "0",
                "pchs_avg_pric": "0",
                "evlu_amt": "0",
                "evlu_pfls_amt": "0",
                "evlu_pfls_rt": "0",
                "market": instrument["market"],
                "currency": instrument["currency"],
                "scope": "candidate",
                "eligible_for_proposal": True,
            }
        )


def _required_string(values: dict[str, Any], key: str, index: int) -> str:
    value = values.get(key)
    if not isinstance(value, str) or not value.strip():
        raise UniverseError(f"instruments[{index}].{key} 값이 필요합니다.")
    return value.strip()
