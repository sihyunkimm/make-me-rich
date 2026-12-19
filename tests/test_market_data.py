import unittest
from decimal import Decimal

from unittest.mock import Mock

from make_me_rich.kis import KisApiError, KisRequestCanceled
from make_me_rich.market_data import (
    carry_price_trend,
    _trend_from_closes,
    add_fx_valuation,
    add_market_context,
    add_price_trend,
)


FX_CONTEXT = {
    "items": [
        {
            "category": "fx",
            "source": {"published_at": "2026-08-12T00:00:00+00:00"},
            "data": {
                "base_currency": "KRW",
                "currency": "USD",
                "value": "1390.5",
                "quote_unit": "1",
            },
        }
    ]
}


class PriceTrendTests(unittest.TestCase):
    def test_reports_multi_day_returns_and_range_position(self):
        # Newest first: today 110, five sessions ago 100, twenty sessions ago 88.
        closes = ["110"] + ["105"] * 4 + ["100"] + ["95"] * 14 + ["88"] + ["80"] * 10

        trend = _trend_from_closes(closes)

        self.assertEqual("10.00", trend["change_rate_5d"])
        self.assertEqual("25.00", trend["change_rate_20d"])
        self.assertEqual("1.00", trend["range_position"])
        self.assertEqual(20, trend["range_days"])

    def test_stops_at_a_corrupt_row_instead_of_shifting_the_window(self):
        # Skipping the bad row would make values[5] the sixth *valid* price and
        # report it as a five-day return, which is quietly wrong.
        trend = _trend_from_closes(["110", "x", "100"] + ["95"] * 20)

        self.assertEqual({}, trend)

    def test_stops_at_a_non_positive_close(self):
        self.assertEqual({}, _trend_from_closes(["110", "105", "0", "100"] + ["95"] * 20))

    def test_too_little_history_reports_nothing(self):
        self.assertEqual({}, _trend_from_closes(["100", "101"]))
        self.assertEqual({}, _trend_from_closes(["100"]))
        self.assertEqual({}, _trend_from_closes([]))

    def test_unexpected_shape_is_tolerated(self):
        # The daily-price response shape is not verified against a live account,
        # so anything unrecognized must degrade to "no trend", never raise.
        self.assertEqual({}, _trend_from_closes(None))
        self.assertEqual({}, _trend_from_closes("abc"))

    def test_omits_windows_without_enough_history(self):
        trend = _trend_from_closes(["110", "105", "104", "103", "102", "100"])

        self.assertEqual("10.00", trend["change_rate_5d"])
        self.assertNotIn("change_rate_20d", trend)

    def test_trend_is_attached_only_to_quoted_positions(self):
        quoted = {"pdno": "005930", "market": "KRX", "market_data": {"price": "110"}}
        unquoted = {"pdno": "000660", "market": "KRX", "market_data": {}}
        client = Mock()
        client.get_domestic_daily_chart.return_value = (
            "삼성전자",
            ["110"] + ["105"] * 4 + ["100"] + ["95"] * 20,
        )

        add_price_trend(client, [quoted, unquoted])

        self.assertEqual("10.00", quoted["market_data"]["change_rate_5d"])
        self.assertNotIn("change_rate_5d", unquoted["market_data"])
        client.get_domestic_daily_chart.assert_called_once_with("005930")

    def test_a_candidate_is_labelled_with_the_brokers_name_for_its_code(self):
        """A candidate carries the name its config gave it, so a mistyped code
        would be approved under the name it was meant to be - and that name is
        what decides fund-or-company and country. The paper quote carries no
        product name; this request carries it in both environments and is
        already made for every quoted symbol."""
        position = {
            "pdno": "069500",
            "prdt_name": "오타난 이름",
            "market": "KRX",
            "market_data": {"price": "108865"},
        }
        client = Mock()
        client.get_domestic_daily_chart.return_value = ("KODEX 200", ["108865"])

        add_price_trend(client, [position])

        self.assertEqual("KODEX 200", position["prdt_name"])
        self.assertEqual("KODEX 200", position["market_data"]["broker_name"])

    def test_an_unnamed_history_leaves_the_configured_name_alone(self):
        position = {
            "pdno": "005930",
            "prdt_name": "삼성전자",
            "market": "KRX",
            "market_data": {"price": "266000"},
        }
        client = Mock()
        client.get_domestic_daily_chart.return_value = ("", ["266000"])

        add_price_trend(client, [position])

        self.assertEqual("삼성전자", position["prdt_name"])

    def test_a_failed_history_lookup_leaves_the_position_usable(self):
        position = {"pdno": "AAPL", "market": "NASD", "market_data": {"price": "300"}}
        client = Mock()
        client.get_overseas_daily_closes.side_effect = KisApiError("조회 실패")

        add_price_trend(client, [position])

        self.assertEqual("300", position["market_data"]["price"])
        self.assertNotIn("change_rate_5d", position["market_data"])

    def test_the_trend_is_measured_from_the_live_quote(self):
        # The newest daily bar keeps moving while the session is open, so a
        # history collected at 09:05 would otherwise report a look-back that was
        # true four hours ago. Reading the newest point from the live quote is
        # what makes the rest of the series safe to keep for the day.
        position = {"pdno": "005930", "market": "KRX", "market_data": {"price": "110"}}
        client = Mock()
        client.get_domestic_daily_chart.return_value = (
            "삼성전자",
            ["999"] + ["105"] * 4 + ["100"] + ["95"] * 20,
        )

        add_price_trend(client, [position])

        self.assertEqual("10.00", position["market_data"]["change_rate_5d"])

    def test_a_canceled_run_is_not_mistaken_for_a_missing_history(self):
        # A KisApiError here means "this symbol has no history, keep going",
        # which would walk the whole candidate list after the user canceled.
        position = {"pdno": "005930", "market": "KRX", "market_data": {"price": "100"}}
        client = Mock()
        client.get_domestic_daily_chart.side_effect = KisRequestCanceled("취소")

        with self.assertRaises(KisRequestCanceled):
            add_price_trend(client, [position])


class FxValuationTests(unittest.TestCase):
    def test_derives_krw_evaluation_when_broker_reports_none(self):
        # KIS paper omits the KRW valuation for overseas holdings, which used to
        # drop them out of the account total and the allocation chart entirely.
        positions = [
            {
                "pdno": "AAPL",
                "scope": "overseas",
                "currency": "USD",
                "hldg_qty": "2",
                "market_data": {"price": "301.10"},
            }
        ]

        add_fx_valuation(positions, FX_CONTEXT, [])

        # 2 shares x $301.10 x 1390.5 KRW/USD
        self.assertEqual(
            Decimal("837359.1"), Decimal(positions[0]["krw_evaluation_amount"])
        )
        self.assertEqual("derived_from_fx_rate", positions[0]["krw_evaluation_source"])

    def test_keeps_broker_supplied_krw_evaluation(self):
        positions = [
            {
                "pdno": "AAPL",
                "scope": "overseas",
                "currency": "USD",
                "hldg_qty": "1",
                "krw_evaluation_amount": "418000",
                "market_data": {"price": "301.10"},
            }
        ]

        add_fx_valuation(positions, FX_CONTEXT, [])

        self.assertEqual("418000", positions[0]["krw_evaluation_amount"])
        self.assertNotIn("krw_evaluation_source", positions[0])

    def test_skips_positions_without_holdings(self):
        positions = [
            {
                "pdno": "AAPL",
                "scope": "overseas",
                "currency": "USD",
                "hldg_qty": "0",
                "market_data": {"price": "301.10"},
            }
        ]

        add_fx_valuation(positions, FX_CONTEXT, [])

        self.assertNotIn("krw_evaluation_amount", positions[0])

    def test_skips_positions_without_known_currency(self):
        positions = [
            {
                "pdno": "AAPL",
                "scope": "overseas",
                "currency": "",
                "hldg_qty": "1",
                "market_data": {"price": "301.10"},
            }
        ]

        add_fx_valuation(positions, FX_CONTEXT, [])

        self.assertNotIn("krw_evaluation_amount", positions[0])

    def test_broker_cash_rate_still_applies(self):
        positions = [
            {
                "pdno": "AAPL",
                "scope": "overseas",
                "currency": "USD",
                "hldg_qty": "1",
                "market_data": {"price": "100"},
            }
        ]

        add_fx_valuation(
            positions, None, [{"currency": "USD", "exchange_rate": "1300"}]
        )

        self.assertEqual("130000", positions[0]["krw_evaluation_amount"])


class CarryPriceTrendTests(unittest.TestCase):
    def test_refreshed_quote_keeps_the_trend_already_computed(self):
        # A quote refresh builds a brand new market_data dict. The 5/20 day
        # figures are daily and cannot have moved during one planning run, so
        # losing them here just blinds every later analysis.
        previous = {
            "price": "100",
            "change_rate_5d": "1.20",
            "change_rate_20d": "-3.40",
            "range_position": "0.65",
            "range_days": 20,
        }
        refreshed = {"price": "101", "change_rate": "0.99"}

        carry_price_trend(previous, refreshed)

        self.assertEqual("1.20", refreshed["change_rate_5d"])
        self.assertEqual("-3.40", refreshed["change_rate_20d"])
        self.assertEqual("0.65", refreshed["range_position"])
        self.assertEqual(20, refreshed["range_days"])
        # The live figures must stay the fresh ones.
        self.assertEqual("101", refreshed["price"])
        self.assertEqual("0.99", refreshed["change_rate"])

    def test_a_freshly_measured_trend_is_not_overwritten_by_an_older_one(self):
        previous = {"change_rate_5d": "1.20"}
        refreshed = {"change_rate_5d": "9.99"}

        carry_price_trend(previous, refreshed)

        self.assertEqual("9.99", refreshed["change_rate_5d"])

    def test_the_brokers_name_survives_a_refresh(self):
        """A refresh replaces market_data whole, and the symbols refreshed are
        the ones the model just chose - so the record that the code resolves to
        the product the order is labelled with went missing on exactly the
        symbols that become orders. Seen on a live run: 43 symbols carried the
        broker's name, the 10 in the proposal did not."""
        previous = {"price": "100", "broker_name": "삼성전기", "change_rate_5d": "1.00"}
        refreshed = {"price": "110"}

        carry_price_trend(previous, refreshed)

        self.assertEqual("삼성전기", refreshed["broker_name"])
        self.assertEqual("1.00", refreshed["change_rate_5d"])

    def test_a_refresh_that_brought_its_own_name_keeps_it(self):
        previous = {"broker_name": "옛 이름"}
        refreshed = {"price": "110", "broker_name": "새 이름"}

        carry_price_trend(previous, refreshed)

        self.assertEqual("새 이름", refreshed["broker_name"])

    def test_nothing_to_carry_is_not_an_error(self):
        refreshed = {"price": "101"}
        carry_price_trend(None, refreshed)
        carry_price_trend({}, refreshed)
        carry_price_trend({"change_rate_5d": "1.0"}, None)
        self.assertEqual({"price": "101"}, refreshed)


if __name__ == "__main__":
    unittest.main()


class BrokerNameTests(unittest.TestCase):
    """The order the user approves is labelled from `prdt_name`.

    A candidate carries the name written into `universe.toml`, not the one its
    code resolves to at the broker, so a mistyped code would be approved under
    the name it was meant to be. The quote already carries the real one.
    """

    def _position(self):
        return {
            "pdno": "360750",
            "prdt_name": "TIGER 미국S&P500",
            "hldg_qty": "0",
            "market": "KRX",
            "currency": "KRW",
            "eligible_for_proposal": True,
        }

    def test_the_name_the_broker_reports_replaces_the_configured_one(self):
        position = self._position()
        client = Mock()
        client.get_domestic_quote.return_value = {
            "stck_prpr": "20000",
            "hts_kor_isnm": "삼성전자",
        }

        add_market_context(client, [position])

        self.assertEqual("삼성전자", position["prdt_name"])
        self.assertEqual("삼성전자", position["market_data"]["broker_name"])

    def test_a_quote_without_a_name_leaves_the_configured_one(self):
        position = self._position()
        client = Mock()
        client.get_domestic_quote.return_value = {"stck_prpr": "20000"}

        add_market_context(client, [position])

        self.assertEqual("TIGER 미국S&P500", position["prdt_name"])
        self.assertNotIn("broker_name", position["market_data"])
