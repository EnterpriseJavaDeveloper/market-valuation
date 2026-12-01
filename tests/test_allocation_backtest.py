import unittest

import numpy as np
import pandas as pd

from analysis import allocation_backtest as ab


def _returns(months=240, seed=5):
    rng = np.random.default_rng(seed)
    index = pd.period_range('1930-01', periods=months, freq='M')
    return pd.DataFrame({'stocks': rng.normal(0.006, 0.045, months), 'cash': rng.normal(0.001, 0.001, months)},
                        index=index)


class PercentileTest(unittest.TestCase):

    def test_rank_uses_only_values_so_far(self):
        index = pd.period_range('1900-01', periods=300, freq='M')
        signal = pd.Series(np.random.default_rng(1).normal(size=300), index=index)
        t = index[200]
        changed = signal.copy()
        changed[changed.index > t] += 10
        a, b = ab.expanding_percentile(signal), ab.expanding_percentile(changed)
        pd.testing.assert_series_equal(a[a.index <= t], b[b.index <= t])

    def test_needs_minimum_history(self):
        index = pd.period_range('1900-01', periods=150, freq='M')
        p = ab.expanding_percentile(pd.Series(range(150), index=index, dtype=float))
        self.assertTrue(p.iloc[:ab.MIN_PERCENTILE_HISTORY - 1].isna().all())
        self.assertEqual(p.iloc[-1], 1.0)  # rising series: the latest value is the highest so far


class RuleTest(unittest.TestCase):

    def test_smooth_maps_cheap_to_most_stocks(self):
        p = pd.Series([0.0, 0.5, 1.0])
        np.testing.assert_allclose(ab.stock_weight(p, 'smooth'), [1.0, 0.9, 0.8])

    def test_thirds(self):
        p = pd.Series([0.1, 0.5, 0.9, np.nan])
        w = ab.stock_weight(p, 'thirds')
        np.testing.assert_allclose(w.iloc[:3], [1.0, 0.9, 0.8])
        self.assertTrue(np.isnan(w.iloc[3]))

    def test_other_ranges(self):
        p = pd.Series([0.0, 0.5, 1.0])
        np.testing.assert_allclose(ab.stock_weight(p, 'smooth', low=0.9), [1.0, 0.95, 0.9])
        np.testing.assert_allclose(ab.stock_weight(p, 'thirds', low=0.9), [1.0, 0.95, 0.9])
        self.assertEqual(ab.rule_label('thirds', 0.9), 'thirds (100% / 95% / 90%)')


class BacktestTest(unittest.TestCase):

    def test_weight_applies_to_the_following_month(self):
        r = _returns(3)
        w = pd.Series([1.0, 0.0, 0.5], index=r.index)
        out = ab.run_strategy(w, r)
        self.assertAlmostEqual(out['return'].iloc[1], r['stocks'].iloc[1])   # held 100% from month 0
        self.assertAlmostEqual(out['return'].iloc[2], r['cash'].iloc[2])     # held 0% from month 1

    def test_fixed_mix_against_itself_is_no_difference(self):
        r = _returns()
        fixed = ab.run_strategy(pd.Series(0.9, index=r.index), r).iloc[1:]
        cmp = ab.compare(fixed, fixed)
        self.assertAlmostEqual(cmp['excess_return'], 0.0)
        self.assertIsNone(cmp['t_nw'])                  # no variation to test
        self.assertIsNone(cmp['t_since_1976'])          # synthetic data ends before 1976

    def test_max_drawdown(self):
        self.assertAlmostEqual(ab.max_drawdown(pd.Series([0.1, -0.5, 0.2])), -0.5)

    def test_bootstrap_p(self):
        rng = np.random.default_rng(2)
        index = pd.period_range('1930-01', periods=600, freq='M')
        noise = pd.Series(rng.normal(0, 0.01, 600), index=index)
        noise -= noise.mean()  # exactly zero mean: nothing to find
        self.assertGreater(ab.block_bootstrap_p(noise, draws=2000), 0.9)
        self.assertLess(ab.block_bootstrap_p(noise + 0.01, draws=2000), 0.01)


class ContributionsTest(unittest.TestCase):

    def test_never_sells_and_routes_toward_target(self):
        r = _returns(24)
        window = pd.DataFrame({'stocks': r['stocks'], 'cash': r['cash']})
        # Target 0% stocks: every contribution goes to cash, nothing is ever bought.
        self.assertAlmostEqual(ab._route(window, 0.0), ab._route(window.assign(stocks=0.0), 0.0))
        # Target 100%: everything goes to stocks.
        all_in = ab._route(window, 1.0)
        expected = 0.0
        for s in window['stocks']:
            expected = expected * (1 + s) + 1.0
        self.assertAlmostEqual(all_in, expected)

    def test_windows_compare_to_fixed_mix(self):
        r = _returns(12 * 35)
        target = pd.Series(0.9, index=r.index)
        windows = ab.contributions_only(target, r, 0.9, years=30)
        self.assertGreater(len(windows), 0)
        np.testing.assert_allclose(windows['relative_wealth'], 0.0, atol=1e-12)


class TBillTest(unittest.TestCase):

    def test_real_cash_return(self):
        index = pd.period_range('1930-01', periods=3, freq='M')
        df = pd.DataFrame({'real_tr_price': [1.0, 1.01, 1.02], 'cpi': [100.0, 101.0, 101.0]}, index=index)
        t_bill = pd.Series([0.002, 0.002, 0.002], index=index)
        out = ab.monthly_real_returns(df, t_bill)
        self.assertAlmostEqual(out['cash'].iloc[1], 1.002 / 1.01 - 1)
        self.assertAlmostEqual(out['cash'].iloc[2], 0.002)


if __name__ == '__main__':
    unittest.main()
