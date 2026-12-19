import io
import tempfile
import unittest
from datetime import date, timedelta
from threading import Event
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch
from http.client import IncompleteRead
from urllib.error import HTTPError, URLError

from make_me_rich.account_sync import (
    PAPER_OVERSEAS_MARKETS,
    add_overseas_krw_values,
    collect_account_snapshot,
    normalize_overseas_positions as _normalize_overseas_positions,
    overseas_markets_for_positions,
)
from make_me_rich.config import KisSettings
from make_me_rich import kis
from make_me_rich.kis import (
    KisApiError,
    KisClient,
    KisRequestCanceled,
    KisResponse,
)


class KisClientTests(unittest.TestCase):
    def test_present_balance_adds_krw_value_to_overseas_position(self):
        positions = [
            {"pdno": "AAPL", "scope": "overseas", "currency": "USD"}
        ]

        add_overseas_krw_values(
            positions,
            [{"pdno": "AAPL", "tr_crcy_cd": "USD", "frcr_evlu_amt2": "438432"}],
        )

        self.assertEqual("438432", positions[0]["krw_evaluation_amount"])

    def test_present_balance_ignores_zero_krw_value(self):
        # KIS paper reports frcr_evlu_amt2 as 0 for overseas holdings. Accepting
        # that erased the position from the account total and allocation chart.
        positions = [{"pdno": "AAPL", "scope": "overseas", "currency": "USD"}]

        add_overseas_krw_values(
            positions,
            [{"pdno": "AAPL", "tr_crcy_cd": "USD", "frcr_evlu_amt2": "0.000000"}],
        )

        self.assertNotIn("krw_evaluation_amount", positions[0])

    def test_overseas_market_currency_falls_back_to_exchange(self):
        # Paper present-balance rows routinely omit tr_crcy_cd/crcy_cd; an empty
        # currency used to propagate into every normalized position and break FX.
        markets = overseas_markets_for_positions(
            [
                {"ovrs_pdno": "AAPL", "ovrs_excg_cd": "NASD"},
                {"ovrs_pdno": "0700", "ovrs_excg_cd": "SEHK"},
            ],
            PAPER_OVERSEAS_MARKETS,
        )

        self.assertEqual((("NASD", "USD"), ("SEHK", "HKD")), markets)

    def test_overseas_market_currency_prefers_reported_code(self):
        markets = overseas_markets_for_positions(
            [{"ovrs_pdno": "AAPL", "ovrs_excg_cd": "NASD", "tr_crcy_cd": "usd"}],
            PAPER_OVERSEAS_MARKETS,
        )

        self.assertEqual((("NASD", "USD"),), markets)

    def test_snapshot_counts_a_holding_once_across_exchange_queries(self):
        # KIS returns the same US holding under more than one exchange query.
        # Counting it per market double-counted the position in the account
        # total and the allocation chart.
        client = Mock()
        client.get_domestic_balance.return_value = {"positions": [], "summary": []}
        client.get_overseas_present_balance.return_value = {
            "positions": [
                {"ovrs_pdno": "BIL", "ovrs_excg_cd": "AMEX", "tr_crcy_cd": "USD"},
                {"ovrs_pdno": "AAPL", "ovrs_excg_cd": "NASD", "tr_crcy_cd": "USD"},
            ],
            "cash": [],
            "summary": [],
        }

        def balance(exchange, currency):
            return {
                "exchange": exchange,
                "currency": currency,
                "positions": [
                    {"ovrs_pdno": "BIL", "ovrs_cblc_qty": "3"},
                    {"ovrs_pdno": "AAPL", "ovrs_cblc_qty": "1"},
                ],
            }

        client.get_overseas_balance.side_effect = balance

        result = collect_account_snapshot(client, "paper")

        symbols = [p["pdno"] for p in result["positions"]]
        self.assertEqual(["BIL", "AAPL"], symbols)
        markets = {p["pdno"]: p["market"] for p in result["positions"]}
        self.assertEqual({"BIL": "AMEX", "AAPL": "NASD"}, markets)

    def test_snapshot_skips_market_queries_without_overseas_holdings(self):
        client = Mock()
        client.get_domestic_balance.return_value = {"positions": [], "summary": []}
        client.get_overseas_present_balance.return_value = {
            "positions": [],
            "cash": [],
            "summary": [],
        }

        result = collect_account_snapshot(client, "paper")

        self.assertEqual([], result["positions"])
        client.get_overseas_balance.assert_not_called()

    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        settings = KisSettings("paper", "key", "secret", "12345678")
        self.client = KisClient(settings, Path(self.temporary_directory.name))

    def test_token_is_cached_and_reused(self):
        self.client._request_json = Mock(
            return_value=KisResponse({"access_token": "token", "expires_in": 3600}, {})
        )

        first = self.client.get_access_token()
        second = self.client.get_access_token()

        self.assertEqual("token", first)
        self.assertEqual("token", second)
        self.client._request_json.assert_called_once()

    def test_balance_uses_paper_tr_id(self):
        self.client.get_access_token = Mock(return_value="token")
        self.client._request_json = Mock(
            return_value=KisResponse(
                {"rt_cd": "0", "output1": [{"pdno": "005930"}], "output2": []},
                {"tr_cont": ""},
            )
        )

        result = self.client.get_domestic_balance()

        self.assertEqual("005930", result["positions"][0]["pdno"])
        self.assertEqual("VTTC8434R", self.client._request_json.call_args.kwargs["headers"]["tr_id"])

    def test_api_error_is_raised(self):
        with self.assertRaisesRegex(KisApiError, "EGW00123"):
            self.client._ensure_success({"rt_cd": "1", "msg_cd": "EGW00123", "msg1": "실패"})

    def test_overseas_balance_uses_exchange_currency_and_paper_tr_id(self):
        self.client.get_access_token = Mock(return_value="token")
        self.client._request_json = Mock(
            return_value=KisResponse(
                {
                    "rt_cd": "0",
                    "output1": {"ovrs_pdno": "AAPL", "ovrs_cblc_qty": "2"},
                    "output2": [],
                },
                {"tr_cont": ""},
            )
        )

        result = self.client.get_overseas_balance("nasd", "usd")

        request = self.client._request_json.call_args.kwargs
        self.assertEqual("VTTS3012R", request["headers"]["tr_id"])
        self.assertEqual("NASD", request["query"]["OVRS_EXCG_CD"])
        self.assertEqual("USD", request["query"]["TR_CRCY_CD"])
        self.assertEqual("AAPL", result["positions"][0]["ovrs_pdno"])

    def test_overseas_present_balance_requests_krw_summary(self):
        self.client.get_access_token = Mock(return_value="token")
        self.client._request_json = Mock(
            return_value=KisResponse(
                {
                    "rt_cd": "0",
                    "output1": [],
                    "output2": [],
                    "output3": {"tot_asst_amt": "320000"},
                },
                {},
            )
        )

        result = self.client.get_overseas_present_balance()

        request = self.client._request_json.call_args.kwargs
        self.assertEqual("VTRP6504R", request["headers"]["tr_id"])
        self.assertEqual("01", request["query"]["WCRC_FRCR_DVSN_CD"])
        self.assertEqual("000", request["query"]["NATN_CD"])
        self.assertEqual("320000", result["summary"][0]["tot_asst_amt"])

    def test_overseas_positions_are_normalized_for_dashboard(self):
        positions = _normalize_overseas_positions(
            {
                "exchange": "NASD",
                "currency": "USD",
                "positions": [
                    {
                        "ovrs_pdno": "AAPL",
                        "ovrs_cblc_qty": "2",
                        "pchs_avg_pric": "150.00",
                        "now_pric2": "160.00",
                        "ovrs_stck_evlu_amt": "320.00",
                        "frcr_evlu_pfls_amt": "20.00",
                        "evlu_pfls_rt": "6.67",
                    }
                ],
            }
        )

        self.assertEqual("AAPL", positions[0]["pdno"])
        self.assertEqual("NASD", positions[0]["market"])
        self.assertEqual("USD", positions[0]["currency"])
        self.assertEqual("overseas", positions[0]["scope"])

    def test_domestic_quote_uses_official_price_endpoint(self):
        self.client.get_access_token = Mock(return_value="token")
        self.client._request_json = Mock(
            return_value=KisResponse(
                {"rt_cd": "0", "output": {"stck_prpr": "70000"}}, {}
            )
        )

        quote = self.client.get_domestic_quote("005930")

        request = self.client._request_json.call_args
        self.assertEqual("/uapi/domestic-stock/v1/quotations/inquire-price", request.args[1])
        self.assertEqual("FHKST01010100", request.kwargs["headers"]["tr_id"])
        self.assertEqual("005930", request.kwargs["query"]["FID_INPUT_ISCD"])
        self.assertEqual("70000", quote["stck_prpr"])

    def test_overseas_quote_maps_balance_exchange_code(self):
        self.client.get_access_token = Mock(return_value="token")
        self.client._request_json = Mock(
            return_value=KisResponse({"rt_cd": "0", "output": {"last": "210.5"}}, {})
        )

        quote = self.client.get_overseas_quote("NASD", "AAPL")

        request = self.client._request_json.call_args
        self.assertEqual("/uapi/overseas-price/v1/quotations/price", request.args[1])
        self.assertEqual("HHDFS00000300", request.kwargs["headers"]["tr_id"])
        self.assertEqual("NAS", request.kwargs["query"]["EXCD"])
        self.assertEqual("AAPL", request.kwargs["query"]["SYMB"])
        self.assertEqual("210.5", quote["last"])

    def test_domestic_paper_buy_uses_limit_order_endpoint(self):
        self.client.get_access_token = Mock(return_value="token")
        self.client._request_json = Mock(
            return_value=KisResponse(
                {
                    "rt_cd": "0",
                    "output": {"ODNO": "12345", "ORD_TMD": "101500"},
                },
                {},
            )
        )

        result = self.client.submit_paper_order(
            {
                "symbol": "005930",
                "market": "KRX",
                "side": "BUY",
                "quantity": 1,
                "limit_price": "70000",
            }
        )

        request = self.client._request_json.call_args
        self.assertEqual("POST", request.args[0])
        self.assertEqual("/uapi/domestic-stock/v1/trading/order-cash", request.args[1])
        self.assertEqual("VTTC0012U", request.kwargs["headers"]["tr_id"])
        self.assertEqual("00", request.kwargs["body"]["ORD_DVSN"])
        self.assertEqual("12345", result["broker_order_number"])

    def test_an_overseas_order_has_no_path_to_the_broker(self):
        """The request body and TR ids that sent one are gone, not guarded.

        A path that cannot be reached is a path that goes wrong unnoticed: the
        모의투자 table carried the live 미국 매도 TR id for as long as it existed,
        and only a real liquidation attempt surfaced it.
        """
        self.client.get_access_token = Mock(return_value="token")
        self.client._request_json = Mock()
        order = {
            "symbol": "AAPL",
            "market": "NASD",
            "side": "SELL",
            "quantity": 1,
            "limit_price": "300.00",
            "broker_order_number": "9",
            "filled_quantity": 0,
        }

        for call in (
            lambda: self.client.submit_paper_order(order),
            lambda: self.client.submit_order(order),
            lambda: self.client.cancel_order(order),
        ):
            with self.assertRaisesRegex(KisApiError, "해외 주문은 지원하지 않습니다"):
                call()

        self.client._request_json.assert_not_called()

    def test_domestic_paper_cancel_uses_original_order_identifiers(self):
        self.client.get_access_token = Mock(return_value="token")
        self.client._request_json = Mock(
            return_value=KisResponse({"rt_cd": "0", "output": {"ODNO": "12346"}}, {})
        )

        result = self.client.cancel_order(
            {
                "symbol": "005930",
                "market": "KRX",
                "quantity": 3,
                "filled_quantity": 1,
                "broker_order_number": "12345",
                "broker_order_org_number": "00123",
            }
        )

        request = self.client._request_json.call_args
        self.assertEqual("VTTC0013U", request.kwargs["headers"]["tr_id"])
        self.assertEqual("02", request.kwargs["body"]["RVSE_CNCL_DVSN_CD"])
        self.assertEqual("Y", request.kwargs["body"]["QTY_ALL_ORD_YN"])
        self.assertEqual("00123", request.kwargs["body"]["KRX_FWDG_ORD_ORGNO"])
        self.assertEqual("12345", request.kwargs["body"]["ORGN_ODNO"])
        self.assertEqual("2", request.kwargs["body"]["ORD_QTY"])
        self.assertEqual("12346", result["broker_order_number"])

    def test_live_domestic_buy_uses_live_order_tr_id(self):
        client = KisClient(
            KisSettings("live", "key", "secret", "12345678"),
            Path(self.temporary_directory.name),
        )
        client.get_access_token = Mock(return_value="token")
        client._request_json = Mock(
            return_value=KisResponse({"rt_cd": "0", "output": {"ODNO": "42"}}, {})
        )

        result = client.submit_order(
            {
                "symbol": "005930",
                "market": "KRX",
                "side": "BUY",
                "quantity": 1,
                "limit_price": "70000",
            }
        )

        request = client._request_json.call_args
        self.assertEqual("TTTC0802U", request.kwargs["headers"]["tr_id"])
        self.assertEqual("70000", request.kwargs["body"]["ORD_UNPR"])
        self.assertEqual("42", result["broker_order_number"])

    def test_domestic_paper_order_history_is_normalized(self):
        self.client.get_access_token = Mock(return_value="token")
        self.client._request_json = Mock(
            return_value=KisResponse(
                {
                    "rt_cd": "0",
                    "output1": [
                        {
                            "odno": "00012345",
                            "pdno": "005930",
                            "ord_qty": "2",
                            "tot_ccld_qty": "1",
                            "avg_prvs": "70100",
                            "rmn_qty": "1",
                            "cncl_yn": "N",
                            "rjct_qty": "0",
                        }
                    ],
                },
                {"tr_cont": ""},
            )
        )

        result = self.client.get_order_history("KRX", date(2026, 7, 3), date(2026, 7, 3))

        request = self.client._request_json.call_args
        self.assertEqual("VTTC0081R", request.kwargs["headers"]["tr_id"])
        self.assertEqual("00", request.kwargs["query"]["CCLD_DVSN"])
        self.assertEqual("00012345", result[0]["broker_order_number"])
        self.assertEqual(1, result[0]["filled_quantity"])
        self.assertEqual("70100", result[0]["average_fill_price"])

    def test_domestic_live_order_history_uses_live_tr_id(self):
        client = KisClient(
            KisSettings("live", "key", "secret", "12345678"),
            Path(self.temporary_directory.name),
        )
        client.get_access_token = Mock(return_value="token")
        client._request_json = Mock(
            return_value=KisResponse({"rt_cd": "0", "output1": []}, {"tr_cont": ""})
        )

        client.get_order_history("KRX", date(2026, 7, 3), date(2026, 7, 3))

        request = client._request_json.call_args
        self.assertEqual("TTTC0081R", request.kwargs["headers"]["tr_id"])

    def test_overseas_paper_order_history_uses_required_broad_filters(self):
        self.client.get_access_token = Mock(return_value="token")
        self.client._request_json = Mock(
            return_value=KisResponse(
                {
                    "rt_cd": "0",
                    "output": {
                        "odno": "9",
                        "pdno": "AAPL",
                        "ft_ord_qty": "2",
                        "ft_ccld_qty": "2",
                        "ft_ccld_unpr3": "301.25",
                        "nccs_qty": "0",
                        "prcs_stat_name": "체결",
                    },
                },
                {"tr_cont": ""},
            )
        )

        result = self.client.get_order_history("NASD", date(2026, 7, 1), date(2026, 7, 3))

        request = self.client._request_json.call_args
        self.assertEqual("VTTS3035R", request.kwargs["headers"]["tr_id"])
        self.assertEqual("", request.kwargs["query"]["PDNO"])
        self.assertEqual("", request.kwargs["query"]["OVRS_EXCG_CD"])
        self.assertEqual("", request.kwargs["query"]["ODNO"])
        self.assertEqual(2, result[0]["filled_quantity"])

    def test_overseas_cancel_history_links_to_original_order(self):
        normalized = self.client._normalize_overseas_execution(
            {
                "odno": "53411",
                "orgn_odno": "53410",
                "pdno": "AAPL",
                "ft_ord_qty": "600",
                "ft_ccld_qty": "0",
                "nccs_qty": "0",
                "prcs_stat_name": "",
                "rvse_cncl_dvsn_name": "취소",
            }
        )

        self.assertEqual("53410", normalized["original_order_number"])
        self.assertTrue(normalized["canceled"])

    def test_paper_requests_are_spaced_at_least_one_second_apart(self):
        clock = Mock(side_effect=[0.0, 0.0, 1.25])
        sleep = Mock()
        client = KisClient(
            self.client.settings,
            Path(self.temporary_directory.name),
            monotonic=clock,
            sleep=sleep,
        )

        client._wait_for_rate_limit()
        client._wait_for_rate_limit()

        sleep.assert_called_once_with(1.25)

    def test_rate_limit_response_is_retried(self):
        error = HTTPError(
            "https://example.test",
            500,
            "Internal Server Error",
            {},
            io.BytesIO('{"msg1":"초당 거래건수를 초과하였습니다."}'.encode()),
        )
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b'{"rt_cd":"0"}'
        response.headers.items.return_value = []
        self.client._wait_for_rate_limit = Mock()
        self.client._sleep = Mock()

        with patch("make_me_rich.kis.urlopen", side_effect=[error, response]) as open_url:
            result = self.client._request_json("GET", "/test")

        self.assertEqual("0", result.body["rt_cd"])
        self.assertEqual(2, open_url.call_count)
        self.client._sleep.assert_called_once_with(2.0)

    def test_gateway_error_is_retried(self):
        error = HTTPError(
            "https://example.test",
            500,
            "Internal Server Error",
            {},
            io.BytesIO(b'{"msg1":"Gateway unavailable"}'),
        )
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b'{"rt_cd":"0"}'
        response.headers.items.return_value = []
        self.client._wait_for_rate_limit = Mock()
        self.client._sleep = Mock()

        with patch("make_me_rich.kis.urlopen", side_effect=[error, response]) as open_url:
            result = self.client._request_json("GET", "/test")

        self.assertEqual("0", result.body["rt_cd"])
        self.assertEqual(2, open_url.call_count)
        self.client._sleep.assert_called_once_with(2.0)

    def test_connection_refusal_is_retried_with_friendly_error(self):
        self.client._wait_for_rate_limit = Mock()
        self.client._sleep = Mock()

        with (
            patch(
                "make_me_rich.kis.urlopen",
                side_effect=URLError(ConnectionRefusedError(10061, "refused")),
            ),
            self.assertRaisesRegex(KisApiError, "잠시 연결되지 않았어요"),
        ):
            self.client._request_json("GET", "/test")

        self.assertEqual(
            [1.0, 2.0, 3.0, 4.0],
            [item.args[0] for item in self.client._sleep.call_args_list],
        )

    def test_timeout_is_retried_with_friendly_error(self):
        self.client._wait_for_rate_limit = Mock()
        self.client._sleep = Mock()

        with (
            patch("make_me_rich.kis.urlopen", side_effect=TimeoutError("timed out")),
            self.assertRaisesRegex(KisApiError, "KIS \uc751\ub2f5\uc774 \uc9c0\uc5f0"),
        ):
            self.client._request_json("GET", "/test")

        self.assertEqual(
            [1.0, 2.0, 3.0, 4.0],
            [item.args[0] for item in self.client._sleep.call_args_list],
        )

    def test_a_truncated_response_is_retried_with_friendly_error(self):
        """A connection that dies mid-body raises from `read()`.

        `urlopen` has already returned by then, so the failure is neither an
        HTTPError nor a URLError and escaped the retry loop entirely: the user
        saw the raw "IncompleteRead(0 bytes read, 12106 more expected)" and the
        quote collection stopped.
        """
        self.client._wait_for_rate_limit = Mock()
        self.client._sleep = Mock()
        response = MagicMock()
        response.__enter__.return_value.read.side_effect = IncompleteRead(b"", 12106)

        with (
            patch("make_me_rich.kis.urlopen", return_value=response),
            self.assertRaisesRegex(KisApiError, "중간에 끊겨"),
        ):
            self.client._request_json("GET", "/test")

        self.assertEqual(
            [1.0, 2.0, 3.0, 4.0],
            [item.args[0] for item in self.client._sleep.call_args_list],
        )

    def test_a_truncated_response_that_recovers_is_not_an_error(self):
        self.client._wait_for_rate_limit = Mock()
        self.client._sleep = Mock()
        failing = MagicMock()
        failing.__enter__.return_value.read.side_effect = IncompleteRead(b"", 12106)
        working = MagicMock()
        working.__enter__.return_value.read.return_value = b'{"rt_cd": "0"}'
        working.__enter__.return_value.headers.items.return_value = []

        with patch(
            "make_me_rich.kis.urlopen", side_effect=[failing, working]
        ):
            response = self.client._request_json("GET", "/test")

        self.assertEqual({"rt_cd": "0"}, response.body)

    def test_a_reset_connection_is_retried(self):
        self.client._wait_for_rate_limit = Mock()
        self.client._sleep = Mock()
        response = MagicMock()
        response.__enter__.return_value.read.side_effect = ConnectionResetError(
            10054, "reset"
        )

        with (
            patch("make_me_rich.kis.urlopen", return_value=response),
            self.assertRaisesRegex(KisApiError, "중간에 끊겨"),
        ):
            self.client._request_json("GET", "/test")

        self.assertEqual(4, self.client._sleep.call_count)

    def test_live_requests_use_conservative_spacing(self):
        settings = KisSettings("live", "key", "secret", "12345678")
        clock = Mock(side_effect=[0.0, 0.0, 0.12])
        sleep = Mock()
        client = KisClient(settings, monotonic=clock, sleep=sleep)

        client._wait_for_rate_limit()
        client._wait_for_rate_limit()

        sleep.assert_called_once_with(0.12)


class DailyCloseCacheTests(unittest.TestCase):
    """Settled history is worth one request per symbol per day.

    Every plan run builds its own client, so without a shared cache the same
    twenty symbols are downloaded again on every run - and in 모의투자 each of
    those requests costs a second and a quarter of enforced spacing.
    """

    def setUp(self):
        kis._DAILY_CLOSES.clear()
        self.addCleanup(kis._DAILY_CLOSES.clear)

    def _client(self, environment="paper"):
        client = KisClient(KisSettings(environment, "key", "secret", "12345678"))
        client.get_access_token = Mock(return_value="token")
        client._request_json = Mock(
            return_value=KisResponse(
                {
                    "rt_cd": "0",
                    "output1": {"hts_kor_isnm": "삼성전자"},
                    "output2": [{"stck_clpr": "100"}, {"stck_clpr": "90"}],
                },
                {},
            )
        )
        return client

    def test_a_later_run_reuses_the_history_the_first_one_paid_for(self):
        first = self._client()
        second = self._client()

        collected = first.get_domestic_daily_chart("005930")
        reused = second.get_domestic_daily_chart("005930")

        # The name comes back from the cache too: losing it on a hit would let
        # the second plan of the day label its orders from the config again.
        self.assertEqual(("삼성전자", ["100", "90"]), reused)
        self.assertEqual(collected, reused)
        second._request_json.assert_not_called()

    def test_each_symbol_is_collected_on_its_own(self):
        client = self._client()

        client.get_domestic_daily_chart("005930")
        client.get_domestic_daily_chart("000660")

        self.assertEqual(2, client._request_json.call_count)

    def test_paper_and_live_histories_stay_apart(self):
        paper = self._client("paper")
        live = self._client("live")
        paper.get_domestic_daily_chart("005930")

        live.get_domestic_daily_chart("005930")

        live._request_json.assert_called_once()

    def test_yesterdays_history_is_not_served_today(self):
        client = self._client()
        kis._DAILY_CLOSES[("paper", "005930", 30)] = ("어제이름", ["1", "2"])
        kis._DAILY_CLOSES_DATE = date.today() - timedelta(days=1)

        self.assertEqual(
            ("삼성전자", ["100", "90"]), client.get_domestic_daily_chart("005930")
        )


class CanceledRunTests(unittest.TestCase):
    def test_a_canceled_run_stops_asking_kis_for_anything(self):
        # Cancel raises in the thread that started the work, not in the worker
        # doing it. Without this the abandoned worker keeps spending the
        # account's request budget, and the run replacing it waits behind those
        # requests at 1.25s apiece.
        event = Event()
        event.set()
        client = KisClient(
            KisSettings("paper", "key", "secret", "12345678"), cancel_event=event
        )

        with (
            patch("make_me_rich.kis.urlopen") as urlopen,
            self.assertRaises(KisRequestCanceled),
        ):
            client._request_json("GET", "/test")

        urlopen.assert_not_called()

    def test_an_uncanceled_run_is_left_alone(self):
        client = KisClient(
            KisSettings("paper", "key", "secret", "12345678"), cancel_event=Event()
        )
        client._wait_for_rate_limit = Mock()
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"rt_cd": "0"}'
        response.__enter__.return_value.headers.items.return_value = []

        with patch("make_me_rich.kis.urlopen", return_value=response):
            result = client._request_json("GET", "/test")

        self.assertEqual({"rt_cd": "0"}, result.body)


if __name__ == "__main__":
    unittest.main()
