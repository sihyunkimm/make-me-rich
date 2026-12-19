from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any


class UniverseError(ValueError):
    pass


#: A paper overseas order is funded by the broker's own per-currency buying
#: power and never touches the 원화 예수금, so an account whose cash is won
#: cannot pay for one. Listing an overseas symbol here used to be accepted and
#: then dropped without a word, which is how a config kept naming five US
#: stocks that no plan could ever act on. Refusing it at the door says so.
SUPPORTED_MARKETS = {"KRX": "KRW"}

#: KRX names, because the plan and the order rows are labelled from here and
#: the broker labels a holding the same way. Half the account read 삼성전자 and
#: the other half Samsung Electronics for the same company, and in the paper
#: environment nothing overwrites these: the quote carries no product name.
_DEFAULT_KRX = (
    ("005930", "삼성전자"), ("000660", "SK하이닉스"),
    ("005380", "현대차"), ("035420", "NAVER"),
    ("035720", "카카오"), ("051910", "LG화학"),
    ("006400", "삼성SDI"), ("068270", "셀트리온"),
    ("207940", "삼성바이오로직스"), ("005490", "POSCO홀딩스"),
    ("012330", "현대모비스"), ("105560", "KB금융"),
    ("055550", "신한지주"), ("086790", "하나금융지주"),
    ("032830", "삼성생명"), ("034730", "SK"),
    ("003550", "LG"), ("015760", "한국전력"),
    ("000270", "기아"), ("028260", "삼성물산"),
    ("096770", "SK이노베이션"), ("009150", "삼성전기"),
    ("018260", "삼성에스디에스"), ("017670", "SK텔레콤"),
    ("066570", "LG전자"), ("030200", "KT"),
    ("010130", "고려아연"), ("097950", "CJ제일제당"),
    ("090430", "아모레퍼시픽"), ("010950", "S-Oil"),
)
#: Every asset class this account can reach, bought on the KRX. Overseas
#: exposure settles from the 원화 예수금 here like any other domestic order,
#: which is what makes a weight request for it reachable at all.
#:
#: Every name below is the one KIS returns for that code, checked against the
#: paper environment on 2026-08-27. Six were wrong when checked: four sponsors
#: had renamed their brand (KBSTAR->RISE, ARIRANG->PLUS, KINDEX->ACE,
#: KOSEF->KIWOOM) and two funds had dropped a TR suffix. A wrong name here is
#: not cosmetic - the fund test and the country test both read it - so a code
#: added to config/universe.toml should be checked the same way.
_DEFAULT_KRX_ETF = (
    # 국내 지수
    ("069500", "KODEX 200"),
    ("102110", "TIGER 200"),
    ("278530", "KODEX 200TR"),
    ("148020", "RISE 200"),
    ("229200", "KODEX 코스닥150"),
    ("232080", "TIGER 코스닥150"),
    # 국내 배당·업종
    ("161510", "PLUS 고배당주"),
    ("091160", "KODEX 반도체"),
    ("091170", "KODEX 은행"),
    # 해외 지수
    ("360750", "TIGER 미국S&P500"),
    ("379800", "KODEX 미국S&P500"),
    ("143850", "TIGER 미국S&P500선물(H)"),
    ("133690", "TIGER 미국나스닥100"),
    ("379810", "KODEX 미국나스닥100"),
    ("195930", "TIGER 유로스탁스50(합성 H)"),
    ("192090", "TIGER 차이나CSI300"),
    ("238720", "ACE 일본Nikkei225(H)"),
    # 채권
    ("153130", "KODEX 단기채권"),
    ("214980", "KODEX 단기채권PLUS"),
    ("114260", "KODEX 국고채3년"),
    ("148070", "KIWOOM 국고채10년"),
    ("273130", "KODEX 종합채권(AA-이상)액티브"),
    ("305080", "TIGER 미국채10년선물"),
    # 원자재
    ("132030", "KODEX 골드선물(H)"),
)
DEFAULT_INSTRUMENTS = [
    {"symbol": symbol, "name": name, "market": "KRX", "currency": "KRW"}
    for symbol, name in (*_DEFAULT_KRX, *_DEFAULT_KRX_ETF)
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
            raise UniverseError(
                f"{symbol}은 KRX 종목이 아니라 후보로 쓸 수 없습니다: {market}. "
                "해외 자산은 KRX에 상장된 해외 지수·채권 ETF로 담으세요."
            )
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
