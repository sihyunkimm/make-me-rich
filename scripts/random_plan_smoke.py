from __future__ import annotations

import argparse
import json
import random
import time
from pathlib import Path

from make_me_rich.cli import (
    _add_fx_valuation,
    _prepare_planning_market_context,
    _refresh_proposal_market_context,
    _save_analysis,
)
from make_me_rich.config import KisSettings, OllamaSettings
from make_me_rich.execution import proposal_execution_violations
from make_me_rich.kis import KisClient
from make_me_rich.ollama_client import ensure_ollama_running
from make_me_rich.risk import RiskEngine, RiskPolicy, build_proposal_risk_plan
from make_me_rich.storage import SnapshotStore


SCENARIOS = (
    (
        "balanced_etf_stocks",
        "S&P 500 ETF 40%, 단기채 ETF 40%, 현금 20%로 구성해.",
    ),
    (
        "country_split",
        "한국 개별주 30%, 미국 개별주 50%, 현금 20%로 구성하고 "
        "개별주는 종목당 최대 15%로 제한해.",
    ),
    (
        "named_core",
        "삼성전자 10%, AAPL 10%, S&P 500 ETF 30%, 단기채 ETF 30%, "
        "현금 20%로 구성해.",
    ),
    (
        "cash_heavy",
        "현금 50%, S&P 500 ETF 25%, 단기채 ETF 25%로 구성해.",
    ),
    (
        "diversified_countries",
        "한국 개별주 40%, 미국 개별주 40%, 현금 20%로 구성하고 "
        "모든 개별주는 종목당 최대 10%로 제한해.",
    ),
    (
        "equity_core",
        "S&P 500 ETF 60%, 개별주 20%, 현금 20%로 구성하고 "
        "개별주는 종목당 최대 10%로 제한해.",
    ),
    (
        "defensive_core",
        "단기채 ETF 60%, 개별주 20%, 현금 20%로 구성하고 "
        "개별주는 종목당 최대 10%로 제한해.",
    ),
    (
        "named_us",
        "AAPL 20%, MSFT 20%, NVDA 20%, 현금 40%로 구성해.",
    ),
    (
        "named_kr",
        "삼성전자 20%, 현대차 20%, NAVER 20%, 현금 40%로 구성해.",
    ),
    (
        "tight_individual_cap",
        "S&P 500 ETF 33%, 단기채 ETF 33%, 개별주 24%, 현금 10%로 구성하고 "
        "개별주는 종목당 최대 8%로 제한해.",
    ),
    (
        "all_cash",
        "현재 보유한 삼성전자를 전량 매도하고 현금 100%로 구성해.",
    ),
    (
        "spy_cash",
        "S&P 500 ETF 80%, 현금 20%로 구성해.",
    ),
    (
        "bond_cash",
        "단기채 ETF 80%, 현금 20%로 구성해.",
    ),
    (
        "five_named_us",
        "AAPL 10%, MSFT 10%, NVDA 10%, GOOGL 10%, META 10%, "
        "현금 50%로 구성해.",
    ),
    (
        "four_way_mix",
        "S&P 500 ETF 20%, 단기채 ETF 20%, 한국 개별주 20%, "
        "미국 개별주 20%, 현금 20%로 구성하고 개별주는 종목당 최대 10%로 제한해.",
    ),
    (
        "spy_country_mix",
        "S&P 500 ETF 50%, 한국 개별주 20%, 미국 개별주 20%, "
        "현금 10%로 구성하고 개별주는 종목당 최대 10%로 제한해.",
    ),
    (
        "six_stock_cap",
        "S&P 500 ETF 30%, 단기채 ETF 30%, 개별주 30%, 현금 10%로 구성하고 "
        "개별주는 종목당 최대 5%로 제한해.",
    ),
    (
        "uneven_mix",
        "S&P 500 ETF 33%, 단기채 ETF 27%, 개별주 20%, 현금 20%로 구성하고 "
        "개별주는 종목당 최대 10%로 제한해.",
    ),
    (
        "named_domestic_core",
        "삼성전자 5%, S&P 500 ETF 45%, 단기채 ETF 30%, 현금 20%로 구성해.",
    ),
    (
        "fully_invested_etfs",
        "S&P 500 ETF 50%, 단기채 ETF 50%, 현금 0%로 구성해.",
    ),
    (
        "three_way_defensive",
        "S&P 500 ETF 40%, 단기채 ETF 30%, 현금 30%로 구성해.",
    ),
    (
        "kr_stocks_cap",
        "한국 개별주 60%, 현금 40%로 구성하고 종목당 최대 15%로 제한해.",
    ),
    (
        "us_stocks_tight_cap",
        "미국 개별주 70%, 현금 30%로 구성하고 종목당 최대 10%로 제한해.",
    ),
    (
        "sell_and_rotate",
        "삼성전자를 전량 매도하고 AAPL 30%, 단기채 ETF 40%, 현금 30%로 구성해.",
    ),
    (
        "two_named_half_cash",
        "삼성전자 25%, AAPL 25%, 현금 50%로 구성해.",
    ),
    (
        "balanced_country_mix",
        "S&P 500 ETF 25%, 단기채 ETF 25%, 한국 개별주 20%, "
        "미국 개별주 20%, 현금 10%로 구성하고 개별주는 종목당 최대 10%로 제한해.",
    ),
    (
        "small_stock_bucket",
        "개별주 10%, 현금 90%로 구성하고 개별주는 종목당 최대 5%로 제한해.",
    ),
    (
        "named_defensive_mix",
        "단기채 ETF 35%, AAPL 15%, 삼성전자 10%, 현금 40%로 구성해.",
    ),
    (
        "uneven_country_stocks",
        "한국 개별주 25%, 미국 개별주 35%, 현금 40%로 구성하고 "
        "개별주는 종목당 최대 10%로 제한해.",
    ),
    (
        "four_named_buckets",
        "S&P 500 ETF 20%, 단기채 ETF 20%, MSFT 20%, NVDA 10%, "
        "현금 30%로 구성해.",
    ),
    (
        "stock_bucket_named_subtarget",
        "개별주 50%로 구성하되 그중 AAPL은 10%로 하고, 현금 50%를 유지해. "
        "개별주는 종목당 최대 15%로 제한해.",
    ),
    (
        "us_bucket_named_subtarget",
        "미국 개별주 60% 중 AAPL은 10%로 하고 현금 40%로 구성해. "
        "개별주는 종목당 최대 15%로 제한해.",
    ),
    (
        "partial_spy_request",
        "S&P 500 ETF 비중을 30%로 맞춰.",
    ),
    (
        "explicit_zero_holding",
        "삼성전자 0%, S&P 500 ETF 50%, 현금 50%로 구성해.",
    ),
    (
        "sell_all_synonym",
        "삼성전자를 전부 매도하고 단기채 ETF 60%, 현금 40%로 구성해.",
    ),
    (
        "sell_everything_synonym",
        "삼성전자를 모두 매도하고 S&P 500 ETF 40%, 현금 60%로 구성해.",
    ),
    (
        "zero_equity_bucket",
        "S&P 500 ETF 0%, 단기채 ETF 50%, 현금 50%로 구성해.",
    ),
    (
        "named_each",
        "삼성전자와 AAPL을 각각 20%로 하고 현금 60%로 구성해.",
    ),
    (
        "named_asymmetric",
        "삼성전자 10%, AAPL은 20%, 나머지는 현금 70%로 구성해.",
    ),
    (
        "country_with_zero_holding",
        "삼성전자는 0%로 만들고 미국 개별주 60%, 현금 40%로 구성해. "
        "미국 개별주는 종목당 최대 15%로 제한해.",
    ),
    (
        "implicit_remainder_cash_etfs",
        "S&P 500 ETF 35%, 단기채 ETF 25%로 하고 나머지는 현금으로 구성해.",
    ),
    (
        "implicit_remainder_cash_named",
        "삼성전자 10%, AAPL 20%로 하고 나머지는 현금으로 구성해.",
    ),
    (
        "partial_sale_and_spy",
        "삼성전자를 전량 매도하고 S&P 500 ETF 비중을 30%로 맞춰.",
    ),
    (
        "kr_bucket_named_subtarget",
        "한국 개별주 50% 중 삼성전자는 10%로 하고 현금 50%로 구성해. "
        "개별주는 종목당 최대 15%로 제한해.",
    ),
    (
        "three_named_each",
        "삼성전자, AAPL, NVDA를 각각 10%로 하고 현금 70%로 구성해.",
    ),
    (
        "partial_keep_current",
        "현재 보유한 삼성전자는 유지하고 S&P 500 ETF만 30%로 맞춰.",
    ),
    (
        "sale_plus_partial_named",
        "삼성전자를 전부 매도하고 AAPL 비중만 20%로 맞춰.",
    ),
    (
        "full_etfs_without_cash_text",
        "S&P 500 ETF 50%, 단기채 ETF 50%로 구성해.",
    ),
    (
        "kr_small_position_cap",
        "한국 개별주 20%, 현금 80%로 구성하고 종목당 최대 4%로 제한해.",
    ),
    (
        "all_cash_without_percentage",
        "보유 종목을 모두 매도하고 전부 현금으로 전환해.",
    ),
    (
        "exact_share_quantities",
        "삼성전자는 0주, AAPL은 3주로 맞춰.",
    ),
    (
        "quantity_with_remainder_cash",
        "AAPL 2주를 보유하고 나머지는 현금으로 구성해.",
    ),
    (
        "two_positive_quantities",
        "AAPL 2주와 MSFT 1주만 보유해.",
    ),
    (
        "quantity_plus_weight",
        "AAPL은 2주로 하고 S&P 500 ETF 비중은 30%로 맞춰.",
    ),
    (
        "cash_first_order",
        "현금 20%, 단기채 ETF 30%, S&P 500 ETF 50%로 구성해.",
    ),
    (
        "two_etfs_each",
        "S&P 500 ETF와 단기채 ETF를 각각 40%로 하고 현금 20%로 구성해.",
    ),
    (
        "keep_exact_current_quantity",
        "삼성전자는 1주를 유지하고 AAPL은 2주로 맞춰.",
    ),
    (
        "all_named_zero_quantities",
        "삼성전자와 AAPL 모두 0주로 맞추고 나머지는 현금으로 구성해.",
    ),
    (
        "three_exact_quantities",
        "AAPL 1주, MSFT 1주, NVDA 2주만 보유해.",
    ),
    (
        "quantity_and_named_weight",
        "AAPL은 2주, 삼성전자는 10%로 하고 나머지는 현금으로 구성해.",
    ),
    (
        "sell_then_quantity",
        "삼성전자를 전량 매도하고 AAPL은 3주로 맞춰.",
    ),
    (
        "keep_then_quantity",
        "삼성전자는 유지하고 AAPL은 3주로 맞춰.",
    ),
    (
        "two_each_quantity",
        "삼성전자와 AAPL을 각각 2주로 맞춰.",
    ),
    (
        "quantity_each_suffix",
        "AAPL과 MSFT를 2주씩 보유해.",
    ),
    (
        "reversed_sale_quantity",
        "AAPL은 3주로 하고 삼성전자는 전부 매도해.",
    ),
    (
        "single_only_quantity",
        "NVDA 2주만 보유해.",
    ),
    (
        "quantity_plus_kr_bucket",
        "AAPL 2주와 한국 개별주 30%로 하고 나머지는 현금으로 구성해.",
    ),
    (
        "exact_etf_quantities_only",
        "SPY 2주와 BIL 10주만 보유해.",
    ),
    (
        "ticker_zero_and_quantity",
        "005930은 0주, AAPL은 2주로 맞춰.",
    ),
    (
        "cash_remainder_first",
        "나머지는 현금으로 하고 삼성전자 10%, AAPL 2주로 맞춰.",
    ),
    (
        "buy_only_quantity",
        "AAPL 2주만 사줘.",
    ),
    (
        "leave_only_two_quantities",
        "SPY 1주와 BIL 5주만 남겨줘.",
    ),
    (
        "shared_zero_then_only",
        "삼성전자와 AAPL은 모두 0주로 하고 SPY 2주만 보유해.",
    ),
    (
        "named_weight_outside_country",
        "AAPL 10%, 한국 개별주 20%로 하고 나머지는 현금으로 구성해.",
    ),
    (
        "two_quantities_keep_holding",
        "AAPL 1주, MSFT 1주로 맞추고 삼성전자는 유지해.",
    ),
    (
        "three_asset_quantities",
        "SPY 1주, BIL 5주, AAPL 1주를 보유해.",
    ),
    (
        "decimal_etf_mix",
        "S&P 500 ETF 33.3%, 단기채 ETF 33.3%, 현금 33.4%로 구성해.",
    ),
    (
        "cap_with_remainder_first",
        "나머지는 현금으로 두고 미국 개별주 40%, 종목당 최대 10%로 제한해.",
    ),
    (
        "shared_full_sale_to_cash",
        "삼성전자와 AAPL을 모두 매도하고 전부 현금으로 전환해.",
    ),
    (
        "zero_named_plus_buckets",
        "AAPL 0주, S&P 500 ETF 40%, 단기채 ETF 30%로 하고 나머지는 현금으로 구성해.",
    ),
    (
        "buy_only_synonym",
        "AAPL 1주만 매수해.",
    ),
    (
        "keep_only_synonym",
        "삼성전자만 유지하고 수량은 2주로 맞춰.",
    ),
    (
        "sell_then_only_one",
        "삼성전자는 전량 매도하고 AAPL은 1주만 보유해.",
    ),
    (
        "remainder_cash_english",
        "AAPL 1주로 맞추고 잔여 자산은 cash로 구성해.",
    ),
    (
        "three_named_each_weight",
        "AAPL, MSFT, NVDA를 각각 10%로 하고 현금 70%로 구성해.",
    ),
    (
        "reordered_decimal_buckets",
        "현금 10%, S&P 500 ETF 45%, 단기채 ETF 45%로 구성해.",
    ),
    (
        "kr_stocks_decimal_cap",
        "한국 개별주 30%로 하고 종목당 최대 7.5%, 나머지는 현금으로 구성해.",
    ),
    (
        "country_mix_cap",
        "한국 개별주 20%, 미국 개별주 30%, 현금 50%로 하고 종목당 최대 10%로 제한해.",
    ),
    (
        "only_named_weight",
        "AAPL 10%만 보유해.",
    ),
    (
        "only_bucket_weight",
        "S&P 500 ETF만 40%로 하고 나머지는 현금으로 구성해.",
    ),
    (
        "two_named_weight_each_suffix",
        "AAPL과 MSFT를 10%씩 보유하고 현금 80%로 구성해.",
    ),
    (
        "three_named_weight_each_suffix",
        "AAPL, MSFT, NVDA를 8%씩 보유하고 현금 76%로 구성해.",
    ),
    (
        "two_named_weight_all",
        "삼성전자와 AAPL 모두 15%로 맞추고 현금 70%로 구성해.",
    ),
    (
        "shared_zero_weight",
        "AAPL과 MSFT를 0%씩으로 하고 S&P 500 ETF 50%, 현금 50%로 구성해.",
    ),
    (
        "sale_plus_shared_weights",
        "삼성전자는 전량 매도하고 AAPL과 MSFT를 10%씩, 현금 80%로 구성해.",
    ),
    (
        "zero_quantity_plus_shared_weights",
        "삼성전자 0주, AAPL과 MSFT를 10%씩 보유하고 나머지는 현금으로 구성해.",
    ),
    (
        "remainder_first_shared_weights",
        "나머지는 현금으로 하고 AAPL과 MSFT를 각각 10%로 맞춰.",
    ),
    (
        "only_shared_weights",
        "AAPL과 MSFT를 10%씩만 보유해.",
    ),
    (
        "decimal_shared_weights",
        "AAPL과 MSFT를 각각 7.5%로 하고 현금 85%로 구성해.",
    ),
    (
        "cash_first_all_weights",
        "현금 60%, 삼성전자와 AAPL 모두 20%로 구성해.",
    ),
    (
        "keep_holding_with_remainder",
        "삼성전자는 현재 수량을 유지하고 AAPL 10%, 나머지는 현금으로 구성해.",
    ),
    (
        "compatible_quantity_and_weight",
        "AAPL은 2주이면서 10%로 맞추고 나머지는 현금으로 구성해.",
    ),
    (
        "semicolon_quantities_only",
        "AAPL 2주; MSFT 1주만 보유해.",
    ),
    (
        "named_weight_and_bond_bucket",
        "AAPL 15%, 단기채 ETF 35%, 현금 50%로 구성해.",
    ),
    (
        "shared_sale_then_buckets",
        "삼성전자와 AAPL을 모두 매도하고 S&P 500 ETF 40%, 단기채 ETF 30%, 현금 30%로 구성해.",
    ),
    (
        "decimal_named_and_bucket",
        "삼성전자와 AAPL을 각각 7.5%로 하고 S&P 500 ETF 35%, 현금 50%로 구성해.",
    ),
    (
        "english_cash_shared_weights",
        "cash 60%, AAPL과 MSFT 모두 20%로 구성해.",
    ),
    (
        "only_us_group_with_cap",
        "미국 개별주만 30%로 하고 종목당 최대 10%, 나머지는 현금으로 구성해.",
    ),
    (
        "punctuated_exact_quantities",
        "005930: 0주 / AAPL: 2주 / MSFT: 1주만 보유해.",
    ),
    (
        "keep_holding_with_spy",
        "삼성전자는 그대로 두고 S&P 500 ETF 30%, 나머지는 현금으로 구성해.",
    ),
    (
        "named_cap_with_etfs",
        "AAPL은 최대 10%로 제한하고 S&P 500 ETF 40%, 단기채 ETF 30%, 나머지는 현금으로 구성해.",
    ),
    (
        "shared_named_caps_with_us_group",
        "AAPL과 MSFT를 각각 최대 10%로 제한하고 미국 개별주 30%, 현금 70%로 구성해.",
    ),
    (
        "held_symbol_cap",
        "삼성전자는 최대 5%로 제한하고 S&P 500 ETF 40%, 나머지는 현금으로 구성해.",
    ),
    (
        "named_cap_suffix",
        "AAPL은 10% 이하로 제한하고 단기채 ETF 40%, 나머지는 현금으로 구성해.",
    ),
    (
        "shared_caps_remainder",
        "AAPL과 MSFT는 각각 최대 8%로 하고 나머지는 현금으로 구성해.",
    ),
    (
        "quantity_with_compatible_cap",
        "AAPL은 2주로 맞추되 최대 15%를 넘지 않게 하고 나머지는 현금으로 구성해.",
    ),
    (
        "zero_quantity_with_cap",
        "AAPL은 0주로 하고 MSFT는 최대 10%, S&P 500 ETF 40%, 나머지는 현금으로 구성해.",
    ),
    (
        "us_group_with_named_cap",
        "미국 개별주 40%로 구성하되 AAPL은 최대 5%, 종목당 최대 10%, 현금 60%로 구성해.",
    ),
    (
        "cash_first_named_caps",
        "현금 70%, AAPL과 MSFT를 각각 최대 10%, 미국 개별주 30%로 구성해.",
    ),
    (
        "named_cap_with_keep",
        "삼성전자는 현재 수량을 유지하고 AAPL은 최대 10%, 단기채 ETF 30%, 나머지는 현금으로 구성해.",
    ),
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="실제 Ollama를 사용하는 주문 없는 랜덤 계획 스모크 테스트"
    )
    parser.add_argument("--db", type=Path, default=Path("data/make-me-rich.db"))
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument(
        "--risk-policy",
        type=Path,
        default=Path("config/risk-policy.example.toml"),
    )
    parser.add_argument("--seed", type=int, default=20260725)
    parser.add_argument("--ordered", action="store_true")
    parser.add_argument("--skip", type=int, default=0)
    parser.add_argument("--limit", type=int, default=len(SCENARIOS))
    parser.add_argument("--continue-on-failure", action="store_true")
    args = parser.parse_args()

    store = SnapshotStore(args.db)
    snapshot = store.latest()
    if not snapshot:
        raise RuntimeError("테스트할 계좌 스냅샷이 없습니다.")

    scenarios = list(SCENARIOS)
    if not args.ordered:
        random.Random(args.seed).shuffle(scenarios)
    scenarios = scenarios[max(0, args.skip) :]
    scenarios = scenarios[: max(1, min(args.limit, len(scenarios)))]
    policy = RiskPolicy.from_toml(args.risk_policy)
    stored_context = store.latest_research_context()
    research_context = stored_context["content"] if stored_context else None
    ensure_ollama_running(OllamaSettings.from_env(args.env_file))
    kis = KisClient(KisSettings.from_env(args.env_file))
    passed = 0
    for index, (name, request) in enumerate(scenarios, 1):
        started = time.monotonic()
        print(
            json.dumps(
                {
                    "event": "case_started",
                    "index": index,
                    "total": len(scenarios),
                    "name": name,
                    "request": request,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        try:
            _prepare_planning_market_context(
                kis,
                snapshot["positions"],
                request,
            )
            _add_fx_valuation(
                snapshot["positions"],
                research_context,
                snapshot.get("overseas_currencies") or [],
            )
            store.update_snapshot_positions(
                snapshot["id"],
                snapshot["positions"],
                reason="random_plan_smoke_market_refresh",
            )
            snapshot = store.get_snapshot(snapshot["id"])
            if not snapshot:
                raise RuntimeError(
                    "시세를 갱신한 계좌 스냅샷을 읽을 수 없습니다."
                )
            _, analysis = _save_analysis(
                store,
                snapshot,
                args.env_file,
                120,
                args.risk_policy,
                user_request=request,
                require_proposal=True,
                quoted_candidates_only=True,
                use_research_context=False,
            )
            proposal = analysis["result"]["proposal"]
            snapshot = _refresh_proposal_market_context(
                store,
                kis,
                snapshot,
                proposal,
            )
            plan = build_proposal_risk_plan(snapshot, proposal)
            violations = [
                {"code": item.code, "message": item.message}
                for item in RiskEngine(policy).evaluate_proposal(plan)
            ]
            violations.extend(
                proposal_execution_violations(snapshot, proposal)
            )
            if violations:
                raise RuntimeError(json.dumps(violations, ensure_ascii=False))
            passed += 1
            print(
                json.dumps(
                    {
                        "event": "case_passed",
                        "index": index,
                        "name": name,
                        "elapsed_seconds": round(time.monotonic() - started, 2),
                        "allocations": [
                            {
                                "symbol": item["symbol"],
                                "target_quantity": item["target_quantity"],
                            }
                            for item in proposal["allocations"]
                        ],
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
        except Exception as exc:
            print(
                json.dumps(
                    {
                        "event": "case_failed",
                        "index": index,
                        "name": name,
                        "elapsed_seconds": round(time.monotonic() - started, 2),
                        "error": str(exc),
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
            if not args.continue_on_failure:
                break

    print(
        json.dumps(
            {
                "event": "summary",
                "passed": passed,
                "attempted": index,
                "requested": len(scenarios),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 0 if passed == len(scenarios) else 1


if __name__ == "__main__":
    raise SystemExit(main())
