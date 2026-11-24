import math
import unittest

import numpy as np
import pandas as pd

from analysis import signal_scorecard as sc
from app.services.valuation_models import MODELS


def _frame(months=300, seed=1, start='1900-01'):
    rng = np.random.default_rng(seed)
    index = pd.period_range(start, periods=months, freq='M')
    earnings = 10 * np.exp(np.cumsum(rng.normal(0.002, 0.01, months)))
    dividends = earnings * 0.5
    price = earnings * 15 * np.exp(rng.normal(0, 0.05, months))
    return pd.DataFrame({'cpi': 10 * np.exp(np.arange(months) * 0.002), 'gs10': rng.uniform(2, 6, months),
                         'real_price': price, 'real_dividend': dividends, 'real_earnings': earnings,
                         'real_tr_price': np.exp(np.cumsum(rng.normal(0.005, 0.03, months)))}, index=index)


class DataTest(unittest.TestCase):

    def test_shiller_october_is_point_one(self):
        self.assertEqual(sc._month(2026.1), pd.Period('2026-10', 'M'))
        self.assertEqual(sc._month(2026.01), pd.Period('2026-01', 'M'))
        self.assertIsNone(sc._month('Date'))

    def test_forward_return_is_annualized_log_return(self):
        df = _frame(48)
        r = sc.forward_returns(df, 12)
        t = df.index[5]
        expected = math.log(df['real_tr_price'][t + 12] / df['real_tr_price'][t])
        self.assertAlmostEqual(r[t], expected)
        self.assertTrue(r.iloc[-12:].isna().all())  # no return beyond the data


class NoLookAheadTest(unittest.TestCase):
    """A signal dated t must not change when data after t changes."""

    def _perturb_after(self, df, t):
        changed = df.copy()
        later = changed.index > t
        for col in ('real_price', 'real_dividend', 'real_earnings', 'gs10'):
            changed.loc[later, col] *= 3
        return changed

    def test_cape_uses_only_lagged_earnings(self):
        df = _frame()
        t = df.index[200]
        changed = df.copy()
        changed.loc[changed.index > t - sc.EARNINGS_LAG, 'real_earnings'] *= 3
        self.assertAlmostEqual(sc.cape(df)[t] / df['real_price'][t], sc.cape(changed)[t] / changed['real_price'][t])

    def test_real_time_model_gap(self):
        df = _frame(200)
        t = df.index[150]
        for model in MODELS.values():
            before = sc.model_gap_real_time(df, model)
            after = sc.model_gap_real_time(self._perturb_after(df, t), model)
            pd.testing.assert_series_equal(before[before.index <= t], after[after.index <= t])

    def test_app_gap_does_use_future_data(self):
        # Documents why the app's displayed gap is scored in-sample only.
        df = _frame(200)
        t = df.index[150]
        before = sc.model_gap_full_sample(df, MODELS['log'])
        after = sc.model_gap_full_sample(self._perturb_after(df, t), MODELS['log'])
        self.assertFalse(np.allclose(before[before.index <= t].dropna(), after[after.index <= t].dropna()))


class OutOfSampleTest(unittest.TestCase):

    def _series(self, predictive, months=600, horizon=12, seed=3):
        rng = np.random.default_rng(seed)
        index = pd.period_range('1920-01', periods=months, freq='M')
        signal = pd.Series(np.cumsum(rng.normal(0, 0.1, months)) * 0.2 + rng.normal(0, 1, months), index=index)
        noise = rng.normal(0, 1, months)
        target = pd.Series((-0.8 * signal + noise) if predictive else noise, index=index)
        return signal, target

    def test_predictive_signal_beats_the_mean(self):
        signal, target = self._series(True)
        forecasts = sc.out_of_sample(signal, target, 12, start=pd.Period('1930-01', 'M'))
        self.assertGreater(sc.oos_r2(forecasts), 0.2)
        self.assertLess(sc.clark_west_p(forecasts, 12), 0.001)

    def test_noise_does_not(self):
        signal, target = self._series(False)
        forecasts = sc.out_of_sample(signal, target, 12, start=pd.Period('1930-01', 'M'))
        self.assertLess(sc.oos_r2(forecasts), 0.02)
        self.assertGreater(sc.clark_west_p(forecasts, 12), 0.01)

    def test_forecasts_use_only_completed_returns(self):
        signal, target = self._series(True, months=200)
        t = pd.Period('1935-06', 'M')
        before = sc.out_of_sample(signal, target, 12, start=t)
        changed = target.copy()
        changed[changed.index > t - 12] += 100  # returns not yet complete at t
        after = sc.out_of_sample(signal, changed, 12, start=t)
        self.assertAlmostEqual(before.at[t, 'model'], after.at[t, 'model'])
        self.assertAlmostEqual(before.at[t, 'mean'], after.at[t, 'mean'])


class StatisticsTest(unittest.TestCase):

    def test_overlap_inflates_ordinary_t(self):
        # Pure noise, 10-year overlapping target: Newey-West t is far smaller than OLS t.
        rng = np.random.default_rng(7)
        shocks = rng.normal(0, 1, 1300)
        x = np.cumsum(rng.normal(0, 1, 1300))[:1180]
        y = pd.Series(shocks).rolling(120).sum().shift(-119).values[:1180]
        ols_t = abs(sc.sm.OLS(y, sc.sm.add_constant(x)).fit().tvalues[1])
        nw_t = abs(sc.hac_ols(y, x, 120).tvalues[1])
        self.assertLess(nw_t, ols_t / 2)

    def test_mean_reversion_half_life(self):
        rng = np.random.default_rng(11)
        phi = 0.5 ** (1 / 24)  # half-life of 24 months
        s = [0.0]
        for _ in range(3000):
            s.append(phi * s[-1] + rng.normal())
        adf_p, half_life = sc.mean_reversion(pd.Series(s))
        self.assertLess(adf_p, 0.01)
        self.assertAlmostEqual(half_life, 2.0, delta=0.6)


if __name__ == '__main__':
    unittest.main()
