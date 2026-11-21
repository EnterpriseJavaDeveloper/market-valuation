import unittest
from datetime import date

import numpy as np
import pandas as pd

from app.models.MarketData import MarketData
from app.services.ShillerDataService import DividendData, ShillerDataService


def _frame(rows):
    return pd.DataFrame(rows, columns=['Date', 'P', 'D', 'E'])


# Shape of the real sheet's tail: Shiller stores October as 2025.1, and the
# newest months have a price but no dividend yet.
ROWS = [
    (2025.09, 6600.0, 78.48, 230.0),
    (2025.1, 6700.0, 78.3553, 231.0),
    (2025.11, 6800.0, 78.2306, 232.0),
    (2026.08, 7400.0, 81.6695, np.nan),
    (2026.09, 7500.0, 81.9895, np.nan),
    (2026.1, 7726.69, np.nan, np.nan),
    (2026.11, 7619.38, np.nan, np.nan),
]


class DividendFromFrameTest(unittest.TestCase):

    def test_latest_dividend_and_year_over_year_growth(self):
        data = ShillerDataService.dividend_from_frame(_frame(ROWS))
        self.assertEqual(data.as_of, date(2026, 9, 1))
        self.assertAlmostEqual(data.dividend, 81.9895)
        self.assertAlmostEqual(data.growth_pct, (81.9895 / 78.48 - 1) * 100)

    def test_october_stored_as_point_one(self):
        # Latest dividend in October: its year-ago row is also written 20xx.1.
        rows = ROWS[:3] + [(2026.1, 7700.0, 82.30, np.nan)]
        data = ShillerDataService.dividend_from_frame(_frame(rows))
        self.assertEqual(data.as_of, date(2026, 10, 1))
        self.assertAlmostEqual(data.growth_pct, (82.30 / 78.3553 - 1) * 100)

    def test_ignores_non_date_and_text_cells(self):
        rows = [('Date', 'P', 'D', 'E'), (np.nan, np.nan, np.nan, np.nan)] + ROWS
        data = ShillerDataService.dividend_from_frame(_frame(rows))
        self.assertEqual(data.as_of, date(2026, 9, 1))

    def test_missing_year_ago_month_is_an_error(self):
        rows = [r for r in ROWS if r[0] != 2025.09]
        with self.assertRaisesRegex(ValueError, '2025-09'):
            ShillerDataService.dividend_from_frame(_frame(rows))

    def test_no_dividends_is_an_error(self):
        with self.assertRaisesRegex(ValueError, 'no dividend data'):
            ShillerDataService.dividend_from_frame(_frame(ROWS[-2:]))


class MarketDataToDictTest(unittest.TestCase):

    def test_dividend_dates_are_serialized(self):
        data = MarketData(23.5, 1.17, 4.95, 81.99, date(2026, 9, 1), 4.47, date(2026, 9, 1))
        self.assertEqual(data.to_dict()['dividend_timestamp'], '2026-09-01')
        self.assertEqual(data.to_dict()['dividend_growth_timestamp'], '2026-09-01')


if __name__ == '__main__':
    unittest.main()
