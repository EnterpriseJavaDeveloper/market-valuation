import math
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
from app.services.ShillerDataService import DividendData, MonthMarketData, MonthNotFinal, ShillerDataService
from app.services.valuation_models import MODELS

LINEAR = SimpleNamespace(intercept=-430.0, treasury=-43.6, dividend=34.2, earnings=14.0)
LOG = SimpleNamespace(intercept=1.2, treasury=-0.026, dividend=1.31, earnings=0.34)
COEFFICIENTS = {'linear': LINEAR, 'log': LOG}
EARNINGS = {
    'trailing': 298.08, 'trailing_date': date(2026, 10, 30),
    'future': 412.86, 'future_date': date(2027, 10, 30),
    'blended': 355.47, 'blended_date': date(2027, 4, 30),
    'max': 422.92, 'max_date': date(2027, 12, 31),
}
STOCK = MarketData(pe_ratio=25.9, div_yield=1.06, treasury_yield=5.13, dividend=81.9895,
                   dividend_timestamp=date(2026, 9, 1), dividend_growth=4.47,
                   dividend_growth_timestamp=date(2026, 9, 1))
MONTHLY = 4.47 / 12 / 100


def _app():
    app = Flask(__name__)
    ctx = app.app_context()
    ctx.push()
    return ctx


def _dividend(months):
    return 81.9895 * (1 + MONTHLY) ** months


class ValueTest(unittest.TestCase):

    def setUp(self):
        self.addCleanup(_app().pop)

    def test_linear_matches_hand_calculation(self):
        valuation = FairMarketValueService.value(STOCK, EARNINGS, 7726.69, MODELS['linear'], LINEAR,
                                                 date(2026, 10, 31))

        def expected(months, earnings):
            return -430.0 - 43.6 * 5.13 + 34.2 * _dividend(months) + 14.0 * earnings

        # Months from the Sep 2026 dividend: Oct 31 2026 -> 1, Oct 30 2027 -> 13,
        # Apr 30 2027 -> 7, Dec 31 2027 -> 15.
        self.assertAlmostEqual(valuation.current_earnings.calculated_price, expected(1, 298.08))
        self.assertAlmostEqual(valuation.future_earnings.calculated_price, expected(13, 412.86))
        self.assertAlmostEqual(valuation.blended_earnings.calculated_price, expected(7, 355.47))
        self.assertAlmostEqual(valuation.max_earnings.calculated_price, expected(15, 422.92))
        self.assertEqual(valuation.current_earnings.earnings_type, "Trailing earnings")
        self.assertEqual(valuation.dividend, 81.9895)

    def test_log_matches_hand_calculation(self):
        valuation = FairMarketValueService.value(STOCK, EARNINGS, 7726.69, MODELS['log'], LOG, date(2026, 10, 31))
        expected = math.exp(1.2 - 0.026 * 5.13 + 1.31 * math.log(_dividend(1)) + 0.34 * math.log(298.08))
        self.assertAlmostEqual(valuation.current_earnings.calculated_price, expected)

    def test_valuation_direction(self):
        valuation = FairMarketValueService.value(STOCK, EARNINGS, 1.0, MODELS['linear'], LINEAR, date(2026, 10, 31))
        self.assertEqual(valuation.current_earnings.valuation, "UNDERVALUED")


class MonthMarketDataTest(unittest.TestCase):

    # Shiller's newest row (Nov) is a partial-month average; Dec has no data yet.
    FRAME = pd.DataFrame({'Date': [2026.09, 2026.1, 2026.11, 2026.12],
                          'P': [7669.41, 7726.69, 7619.38, np.nan],
                          'Rate GS10': [4.99, 5.13, 4.88, np.nan]})

    def test_finished_month(self):
        data = ShillerDataService.month_market_data_from_frame(self.FRAME, date(2026, 10, 1))
        self.assertEqual(data, MonthMarketData(price=7726.69, treasury_yield=5.13))

    def test_newest_month_is_not_final(self):
        with self.assertRaisesRegex(MonthNotFinal, '2026-11.*2026-12'):
            ShillerDataService.month_market_data_from_frame(self.FRAME, date(2026, 11, 1))

    def test_month_without_price_is_an_error(self):
        with self.assertRaisesRegex(ValueError, '2026-12'):
            ShillerDataService.month_market_data_from_frame(self.FRAME, date(2026, 12, 1))

    def test_latest_treasury_yield_is_the_newest_month_even_if_partial(self):
        self.assertEqual(ShillerDataService.latest_treasury_yield_from_frame(self.FRAME), (4.88, date(2026, 11, 1)))

    def test_month_not_in_file_is_an_error(self):
        with self.assertRaisesRegex(ValueError, '2027-01'):
            ShillerDataService.month_market_data_from_frame(self.FRAME, date(2027, 1, 1))


class DividendAsOfTest(unittest.TestCase):

    FRAME = pd.DataFrame({'Date': [2024.09, 2025.09, 2025.1, 2026.09, 2026.1],
                          'P': 1.0, 'D': [70.0, 77.0, 78.0, 81.99, np.nan], 'E': 1.0})

    def test_latest_dividend_at_or_before_month(self):
        data = ShillerDataService.dividend_from_frame(self.FRAME, as_of=date(2025, 9, 1))
        self.assertEqual(data.as_of, date(2025, 9, 1))
        self.assertAlmostEqual(data.growth_pct, (77.0 / 70.0 - 1) * 100)

    def test_month_without_dividend_uses_latest_before_it(self):
        data = ShillerDataService.dividend_from_frame(self.FRAME, as_of=date(2026, 10, 1))
        self.assertEqual(data.as_of, date(2026, 9, 1))

    def test_no_dividend_before_month_is_an_error(self):
        with self.assertRaisesRegex(ValueError, 'at or before 2024-01'):
            ShillerDataService.dividend_from_frame(self.FRAME, as_of=date(2024, 1, 1))


class MonthlyValuationsTest(unittest.TestCase):

    def setUp(self):
        self.addCleanup(_app().pop)
        self.db = mock.MagicMock()
        patches = [
            mock.patch.object(fmv_module, 'db', self.db),
            mock.patch.object(FairMarketValueService, 'first_valuation_month', date(2026, 10, 1)),
            mock.patch.object(ShillerDataService, 'coefficients', side_effect=lambda m: COEFFICIENTS[m]),
            mock.patch.object(ShillerDataService, 'latest_dividend',
                              return_value=DividendData(81.9895, 4.47, date(2026, 9, 1))),
            mock.patch.object(ShillerDataService, 'month_market_data',
                              return_value=MonthMarketData(7726.69, 5.13)),
            mock.patch.object(fmv_module.FactSetEarningsService, 'report_as_of',
                              return_value='report'),
            mock.patch.object(fmv_module.FactSetEarningsService, 'compute_earnings',
                              return_value=EARNINGS),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _run(self, today, rows=()):
        """rows: (month, model) pairs that already have a saved row."""
        with mock.patch.object(FairMarketValueService, '_has_row_in_month',
                               side_effect=lambda month, model: (month, model) in rows):
            return FairMarketValueService.save_monthly_valuations(today=today)

    def _saved_rows(self):
        return [c.args[0] for c in self.db.session.add.call_args_list]

    def test_one_row_per_model_dated_the_first(self):
        saved = self._run(today=date(2026, 11, 20))
        # October is finished; November is the current month and gets no row yet.
        self.assertEqual(saved, [(date(2026, 10, 1), 'linear'), (date(2026, 10, 1), 'log')])
        rows = self._saved_rows()
        self.assertEqual([r.model for r in rows], ['linear', 'log'])
        for row in rows:
            self.assertEqual(row.event_time, datetime(2026, 10, 1))
            self.assertEqual(row.current_price, 7726.69)
            self.assertEqual(row.treasury_yield, 5.13)
            self.assertAlmostEqual(row.calculated_earnings, 298.08)
        self.assertNotAlmostEqual(rows[0].calculated_price, rows[1].calculated_price)
        # Inputs are gathered once per month, as of that month, not once per model.
        fmv_module.FactSetEarningsService.report_as_of.assert_called_once_with(date(2026, 10, 31))
        ShillerDataService.month_market_data.assert_called_once_with(date(2026, 10, 1), require_final=True)
        ShillerDataService.latest_dividend.assert_called_once_with(as_of=date(2026, 10, 1))

    def test_history_starts_at_first_valuation_month(self):
        saved = self._run(today=date(2027, 1, 5))
        self.assertEqual(sorted({m for m, _ in saved}), [date(2026, 10, 1), date(2026, 11, 1), date(2026, 12, 1)])

    def test_only_missing_models_are_filled(self):
        saved = self._run(today=date(2026, 11, 20), rows={(date(2026, 10, 1), 'linear')})
        self.assertEqual(saved, [(date(2026, 10, 1), 'log')])

    def test_skips_months_every_model_already_has(self):
        rows = {(date(2026, 11, 1), 'linear'), (date(2026, 11, 1), 'log')}
        saved = self._run(today=date(2027, 1, 5), rows=rows)
        self.assertEqual([m for m, _ in saved], [date(2026, 10, 1)] * 2 + [date(2026, 12, 1)] * 2)

    def test_nothing_to_do_before_a_month_ends(self):
        self.assertEqual(self._run(today=date(2026, 10, 15)), [])
        self.db.session.add.assert_not_called()

    def test_month_not_final_in_shiller_waits(self):
        ShillerDataService.month_market_data.side_effect = [MonthMarketData(7726.69, 5.13),
                                                            MonthNotFinal('partial')]
        saved = self._run(today=date(2026, 12, 3))
        self.assertEqual([m for m, _ in saved], [date(2026, 10, 1)] * 2)

    def test_month_without_inputs_does_not_stop_the_rest(self):
        ShillerDataService.month_market_data.side_effect = [ValueError('no data'),
                                                            MonthMarketData(7619.38, 4.88)]
        saved = self._run(today=date(2026, 12, 3))
        self.assertEqual(saved, [(date(2026, 11, 1), 'linear'), (date(2026, 11, 1), 'log')])

    def test_one_model_failing_does_not_stop_the_others(self):
        def coefficients(model):
            if model == 'linear':
                raise KeyError(model)
            return COEFFICIENTS[model]

        ShillerDataService.coefficients.side_effect = coefficients
        saved = self._run(today=date(2026, 11, 20))
        self.assertEqual(saved, [(date(2026, 10, 1), 'log')])
        self.db.session.rollback.assert_called_once()


class ProvisionalValuationsTest(unittest.TestCase):

    def setUp(self):
        app = Flask(__name__)
        app.config['CACHE_TYPE'] = 'SimpleCache'
        fmv_module.cache.init_app(app)
        ctx = app.app_context()
        ctx.push()
        self.addCleanup(ctx.pop)
        fmv_module.cache.clear()
        self.db = mock.MagicMock()
        self.last_saved = datetime(2026, 10, 1)
        self.db.session.query.return_value.filter.return_value.scalar.side_effect = lambda: self.last_saved
        live = FairMarketValueService.value(STOCK, EARNINGS, 6900.0, MODELS['linear'], LINEAR, date(2026, 11, 20))
        patches = [
            mock.patch.object(fmv_module, 'db', self.db),
            mock.patch.object(ShillerDataService, 'coefficients', side_effect=lambda m: COEFFICIENTS[m]),
            mock.patch.object(ShillerDataService, 'latest_dividend',
                              return_value=DividendData(81.9895, 4.47, date(2026, 9, 1))),
            mock.patch.object(ShillerDataService, 'month_market_data',
                              return_value=MonthMarketData(7619.38, 4.88)),
            mock.patch.object(fmv_module.FactSetEarningsService, 'report_as_of', return_value='report'),
            mock.patch.object(fmv_module.FactSetEarningsService, 'compute_earnings', return_value=EARNINGS),
            mock.patch.object(fmv_module.MarketValueService, 'download_market_values', return_value=STOCK),
            mock.patch.object(fmv_module.StockQuoteService, 'download_quote',
                              return_value=SimpleNamespace(close=6918.45, open=6894.31)),
            mock.patch.object(FairMarketValueService, 'calculate_fair_market_value', return_value=live),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_current_month_is_valued_live(self):
        rows = FairMarketValueService.provisional_valuations('linear', today=date(2026, 11, 20))
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertTrue(row.provisional)
        self.assertEqual((row.event_time, row.model, row.current_price), (datetime(2026, 11, 1), 'linear', 6918.45))
        self.assertAlmostEqual(row.calculated_earnings, 298.08)
        FairMarketValueService.calculate_fair_market_value.assert_called_once_with('linear')
        self.db.session.add.assert_not_called()

    def test_finished_month_not_yet_saved_is_included(self):
        rows = FairMarketValueService.provisional_valuations('log', today=date(2026, 12, 5))
        self.assertEqual([r.event_time for r in rows], [datetime(2026, 11, 1), datetime(2026, 12, 1)])
        self.assertTrue(all(r.provisional for r in rows))
        self.assertEqual(rows[0].current_price, 7619.38)  # Shiller's (partial) November average
        ShillerDataService.month_market_data.assert_called_once_with(date(2026, 11, 1), require_final=False)
        fmv_module.FactSetEarningsService.report_as_of.assert_called_once_with(date(2026, 11, 30))

    def test_finished_month_inputs_are_cached(self):
        for _ in range(3):
            FairMarketValueService.provisional_valuations('log', today=date(2026, 12, 5))
        fmv_module.FactSetEarningsService.report_as_of.assert_called_once()

    def test_no_saved_rows_gives_only_the_current_month(self):
        self.last_saved = None
        rows = FairMarketValueService.provisional_valuations('linear', today=date(2026, 11, 20))
        self.assertEqual([r.event_time for r in rows], [datetime(2026, 11, 1)])

    def test_live_failure_still_returns_finished_months(self):
        FairMarketValueService.calculate_fair_market_value.side_effect = RuntimeError('quote unavailable')
        rows = FairMarketValueService.provisional_valuations('linear', today=date(2026, 12, 5))
        self.assertEqual([r.event_time for r in rows], [datetime(2026, 11, 1)])

    def test_schema_marks_provisional_rows(self):
        from app.schemas.earnings_schema import EarningsSchema
        row = FairMarketValueService.provisional_valuations('linear', today=date(2026, 11, 20))[0]
        saved = fmv_module._earnings_row(FairMarketValueService.value(
            STOCK, EARNINGS, 7726.69, MODELS['linear'], LINEAR, date(2026, 10, 31)), 5.13, 7726.69,
            datetime(2026, 10, 1), 'linear')
        dumped = EarningsSchema(many=True).dump([saved, row])
        self.assertEqual([d['provisional'] for d in dumped], [False, True])


if __name__ == '__main__':
    unittest.main()
