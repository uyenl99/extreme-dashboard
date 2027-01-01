import unittest

from generate_momentum_stocks_preview import first_nyse_session_on_or_after


class MomentumStocksSessionTests(unittest.TestCase):
    def test_new_year_holiday(self):
        self.assertEqual(str(first_nyse_session_on_or_after("2027-01-01").date()), "2027-01-04")

    def test_weekend(self):
        self.assertEqual(str(first_nyse_session_on_or_after("2026-11-01").date()), "2026-11-02")

    def test_regular_trading_day(self):
        self.assertEqual(str(first_nyse_session_on_or_after("2026-12-01").date()), "2026-12-01")


if __name__ == "__main__":
    unittest.main()
