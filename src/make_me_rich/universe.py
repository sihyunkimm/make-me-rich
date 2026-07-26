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

_DEFAULT_KRX = (
    ("005930", "Samsung Electronics"), ("000660", "SK hynix"),
    ("005380", "Hyundai Motor"), ("035420", "NAVER"),
    ("035720", "Kakao"), ("051910", "LG Chem"),
    ("006400", "Samsung SDI"), ("068270", "Celltrion"),
    ("207940", "Samsung Biologics"), ("005490", "POSCO Holdings"),
    ("012330", "Hyundai Mobis"), ("105560", "KB Financial"),
    ("055550", "Shinhan Financial"), ("086790", "Hana Financial"),
    ("032830", "Samsung Life"), ("034730", "SK Inc."),
    ("003550", "LG Corp."), ("015760", "Korea Electric Power"),
    ("000270", "Kia"), ("028260", "Samsung C&T"),
    ("096770", "SK Innovation"), ("009150", "Samsung Electro-Mechanics"),
    ("018260", "Samsung SDS"), ("017670", "SK Telecom"),
    ("066570", "LG Electronics"), ("030200", "KT"),
    ("010130", "Korea Zinc"), ("097950", "CJ CheilJedang"),
    ("090430", "Amorepacific"), ("010950", "S-Oil"),
)
_DEFAULT_US = (
    ("SPY", "SPDR S&P 500 ETF", "AMEX"), ("QQQ", "Invesco QQQ ETF", "NASD"),
    ("BIL", "SPDR Bloomberg 1-3 Month T-Bill ETF", "AMEX"),
    ("SGOV", "iShares 0-3 Month Treasury Bond ETF", "AMEX"),
    ("AAPL", "Apple", "NASD"), ("MSFT", "Microsoft", "NASD"),
    ("NVDA", "NVIDIA", "NASD"), ("AMZN", "Amazon", "NASD"),
    ("GOOGL", "Alphabet", "NASD"), ("META", "Meta Platforms", "NASD"),
    ("TSLA", "Tesla", "NASD"), ("AVGO", "Broadcom", "NASD"),
    ("NFLX", "Netflix", "NASD"), ("AMD", "Advanced Micro Devices", "NASD"),
    ("COST", "Costco", "NASD"), ("LLY", "Eli Lilly", "NYSE"),
    ("CRM", "Salesforce", "NYSE"), ("ORCL", "Oracle", "NYSE"),
    ("INTC", "Intel", "NASD"), ("PEP", "PepsiCo", "NASD"),
    ("JPM", "JPMorgan Chase", "NYSE"), ("V", "Visa", "NYSE"),
    ("MA", "Mastercard", "NYSE"), ("JNJ", "Johnson & Johnson", "NYSE"),
    ("PG", "Procter & Gamble", "NYSE"), ("KO", "Coca-Cola", "NYSE"),
    ("WMT", "Walmart", "NYSE"), ("XOM", "Exxon Mobil", "NYSE"),
    ("UNH", "UnitedHealth", "NYSE"), ("HD", "Home Depot", "NYSE"),
    ("DIS", "Walt Disney", "NYSE"), ("BAC", "Bank of America", "NYSE"),
)
DEFAULT_INSTRUMENTS = [
    {"symbol": symbol, "name": name, "market": "KRX", "currency": "KRW"}
    for symbol, name in _DEFAULT_KRX
] + [
    {"symbol": symbol, "name": name, "market": market, "currency": "USD"}
    for symbol, name, market in _DEFAULT_US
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
    return _merge_default_instruments(instruments)


def _merge_default_instruments(
    instruments: list[dict[str, str]],
) -> list[dict[str, str]]:
    merged = {item["symbol"]: dict(item) for item in DEFAULT_INSTRUMENTS}
    merged.update({item["symbol"]: item for item in instruments})
    return list(merged.values())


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
