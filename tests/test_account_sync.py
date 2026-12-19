import unittest
from unittest.mock import Mock

from make_me_rich.account_sync import enrich_snapshot_valuation
from make_me_rich.kis import KisApiError


class SnapshotValuationTests(unittest.TestCase):
    def test_one_unquotable_holding_does_not_cost_the_others_their_price(self):
        """The quote loop raises on the first symbol it cannot read, and this
        used to catch that for the whole batch - so a halted holding early in
        the list left every holding after it with no price, which is the zero
        valuation this function exists to prevent."""
        balance = {
            "positions": [
                {"pdno": "005930", "market": "KRX", "currency": "KRW", "hldg_qty": "1"},
                {"pdno": "000660", "market": "KRX", "currency": "KRW", "hldg_qty": "2"},
                {"pdno": "005380", "market": "KRX", "currency": "KRW", "hldg_qty": "3"},
            ]
        }
        client = Mock()
        client.get_domestic_quote.side_effect = lambda symbol: (
            {} if symbol == "000660" else {"stck_prpr": "1000"}
        )

        enrich_snapshot_valuation(client, balance, None)

        priced = {
            position["pdno"]: (position.get("market_data") or {}).get("price")
            for position in balance["positions"]
        }
        self.assertEqual({"005930": "1000", "000660": None, "005380": "1000"}, priced)

    def test_a_failing_first_holding_still_leaves_the_snapshot_usable(self):
        balance = {
            "positions": [
                {"pdno": "000660", "market": "KRX", "currency": "KRW", "hldg_qty": "2"},
                {"pdno": "005930", "market": "KRX", "currency": "KRW", "hldg_qty": "1"},
            ]
        }
        client = Mock()
        client.get_domestic_quote.side_effect = KisApiError("조회 실패")

        enrich_snapshot_valuation(client, balance, None)

        self.assertTrue(
            all("market_data" not in p for p in balance["positions"])
        )


if __name__ == "__main__":
    unittest.main()
