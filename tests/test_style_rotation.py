import unittest

import numpy as np
import pandas as pd

from analysis import style_rotation as sr
from analysis.allocation_backtest import compare, run_strategy, stock_weight


class RealReturnsTest(unittest.TestCase):

    def test_defensive_is_half_value_half_dividend_after_inflation(self):
        index = pd.period_range('1990-01', periods=2, freq='M')
        groups = pd.DataFrame({'tech': [0.0, 0.05], 'value': [0.0, 0.02], 'dividend': [0.0, 0.04],
                               'market': [0.0, 0.03], 'rf': [0.0, 0.003]}, index=index)
        cpi = pd.Series([100.0, 101.0], index=index)
        out = sr.real_returns(groups, cpi)
        self.assertAlmostEqual(out['defensive'].iloc[1], 1.03 / 1.01 - 1)
        self.assertAlmostEqual(out['tech'].iloc[1], 1.05 / 1.01 - 1)


class WeightsTest(unittest.TestCase):

    def test_tech_weight_stays_between_core_and_max(self):
        p = pd.Series(np.linspace(0, 1, 11))
        for rule in ('smooth', 'thirds'):
            w = stock_weight(p, rule, sr.CORE, sr.MAX_TECH)
            self.assertAlmostEqual(w.max(), sr.MAX_TECH)  # cheapest market: most tech
            self.assertAlmostEqual(w.min(), sr.CORE)      # most expensive: just the core

    def test_label(self):
        self.assertEqual(sr.rule_label('thirds', 0.3, 0.5), 'thirds (50% / 40% / 30% tech)')


class BenchmarkTest(unittest.TestCase):

    def test_fixed_blend_against_itself_is_no_difference(self):
        rng = np.random.default_rng(3)
        index = pd.period_range('1990-01', periods=240, freq='M')
        pair = pd.DataFrame({'stocks': rng.normal(0.01, 0.07, 240), 'cash': rng.normal(0.006, 0.04, 240)}, index=index)
        fixed = run_strategy(pd.Series(0.4, index=index), pair).iloc[1:]
        self.assertAlmostEqual(compare(fixed, fixed)['excess_return'], 0.0)


if __name__ == '__main__':
    unittest.main()
