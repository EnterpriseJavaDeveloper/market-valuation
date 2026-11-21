import unittest
from datetime import date, datetime
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pandas as pd
from flask import Flask

from app.models.MarketData import MarketData
from app.services import FairMarketValueService as fmv_module
from app.services.FairMarketValueService import FairMarketValueService
from app.services.ShillerDataService import DividendData, MonthMarketData, ShillerDataService

COEFFICIENTS = SimpleNamespace(intercept=-430.0, treasury=-43.6, dividend=34.2, earnings=14.0)
EARNINGS = {
    'trailing': 298.08, 'trailing_date': date(2026, 10, 30),
    'future': 412.86, 'future_date': date(2027, 10, 30),
    'blended': 355.47, 'blended_date': date(2027, 4, 30),
    'max': 422.92, 'max_date': date(2027, 12, 31),
}
STOCK = MarketData(pe_ratio=25.9, div_yield=1.06, treasury_yield=5.13, dividend=81.9895,
                   dividend_timestamp=date(2026, 9, 1), dividend_growth=4.47,
                   dividend_growth_timestamp=date(2026, 9, 1))


def _app():
    app = Flask(__name__)
    ctx = app.app_context()
    ctx.push()
    return ctx


class ValueTest(unittest.TestCase):

    def setUp(self):
        self.addCleanup(_app().pop)

    def test_matches_hand_calculation(self):
        valuation = FairMarketValueService.value(STOCK, EARNINGS, 7726.69, COEFFICIENTS, date(2026, 10, 31))
        monthly = 4.47 / 12 / 100

        def expected(months, earnings):
            dividend = 81.9895 * (1 + monthly) ** months
            return -430.0 - 43.6 * 5.13 + 34.2 * dividend + 14.0 * earnings

        # Months from the Sep 2026 dividend: Oct 31 2026 -> 1, Oct 30 2027 -> 13,
        # Apr 30 2027 -> 7, Dec 31 2027 -> 15.
        self.assertAlmostEqual(valuation.current_earnings.calculated_price, expected(1, 298.08))
        self.assertAlmostEqual(valuation.future_earnings.calculated_price, expected(13, 412.86))
        self.assertAlmostEqual(valuation.blended_earnings.calculated_price, expected(7, 355.47))
        self.assertAlmostEqual(valuation.max_earnings.calculated_price, expected(15, 422.92))
        self.assertEqual(valuation.current_earnings.earnings_type, "Trailing earnings")
        self.assertEqual(valuation.dividend, 81.9895)

    def test_valuation_direction(self):
        valuation = FairMarketValueService.value(STOCK, EARNINGS, 1.0, COEFFICIENTS, date(2026, 10, 31))
        self.assertEqual(valuation.current_earnings.valuation, "UNDERVALUED")


class MonthMarketDataTest(unittest.TestCase):

    FRAME = pd.DataFrame({'Date': [2026.09, 2026.1, 2026.11, 2026.12],
                          'P': [7669.41, 7726.69, 7619.38, np.nan],
                          'Rate GS10': [4.99, 5.13, 4.88, np.nan]})

    def test_october_row(self):
        data = ShillerDataService.month_market_data_from_frame(self.FRAME, date(2026, 10, 1))
        self.assertEqual(data, MonthMarketData(price=7726.69, treasury_yield=5.13))

    def test_month_without_price_is_an_error(self):
        with self.assertRaisesRegex(ValueError, '2026-12'):
            ShillerDataService.month_market_data_from_frame(self.FRAME, date(2026, 12, 1))

    def test_month_not_in_file_is_an_error(self):
        with self.assertRaisesRegex(ValueError, '2027-01'):
            ShillerDataService.month_market_data_from_frame(self.FRAME, date(2027, 1, 1))


class BackfillTest(unittest.TestCase):

    def setUp(self):
        self.addCleanup(_app().pop)
        self.db = mock.MagicMock()
        patches = [
            mock.patch.object(fmv_module, 'db', self.db),
            mock.patch.object(ShillerDataService, 'initialize_shiller_data',
                              return_value={'lastdate': '2026/09/01'}),
            mock.patch.object(ShillerDataService, 'latest_dividend',
                              return_value=DividendData(81.9895, 4.47, date(2026, 9, 1))),
            mock.patch.object(ShillerDataService, 'month_market_data',
                              return_value=MonthMarketData(7726.69, 5.13)),
            mock.patch.object(fmv_module.FactSetEarningsService, 'report_as_of',
                              return_value='report'),
            mock.patch.object(fmv_module.FactSetEarningsService, 'compute_earnings',
                              return_value=EARNINGS),
            mock.patch.object(FairMarketValueService, 'load_coefficients', return_value=COEFFICIENTS),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _run(self, today, months_with_rows=()):
        with mock.patch.object(FairMarketValueService, '_has_row_in_month',
                               side_effect=lambda m: m in months_with_rows):
            return FairMarketValueService.backfill_missing_months(today=today)

    def test_fills_finished_months_after_shiller_data(self):
        saved = self._run(today=date(2026, 11, 20))
        # October is finished; November is the current month and stays live.
        self.assertEqual(saved, [date(2026, 10, 1)])
        row = self.db.session.add.call_args.args[0]
        self.assertEqual(row.event_time, datetime(2026, 10, 31, 16, 0))
        self.assertEqual(row.current_price, 7726.69)
        self.assertEqual(row.treasury_yield, 5.13)
        self.assertAlmostEqual(row.calculated_earnings, 298.08)
        fmv_module.FactSetEarningsService.report_as_of.assert_called_once_with(date(2026, 10, 31))
        ShillerDataService.month_market_data.assert_called_once_with(date(2026, 10, 1))

    def test_skips_months_that_already_have_a_row(self):
        saved = self._run(today=date(2027, 1, 5), months_with_rows={date(2026, 11, 1)})
        self.assertEqual(saved, [date(2026, 10, 1), date(2026, 12, 1)])

    def test_nothing_to_do_in_month_after_shiller_data(self):
        self.assertEqual(self._run(today=date(2026, 10, 15)), [])
        self.db.session.add.assert_not_called()

    def test_one_failed_month_does_not_stop_the_rest(self):
        ShillerDataService.month_market_data.side_effect = [ValueError('no data'),
                                                            MonthMarketData(7619.38, 4.88)]
        saved = self._run(today=date(2026, 12, 3))
        self.assertEqual(saved, [date(2026, 11, 1)])
        self.db.session.rollback.assert_called_once()


if __name__ == '__main__':
    unittest.main()
