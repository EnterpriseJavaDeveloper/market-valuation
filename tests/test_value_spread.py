import unittest

import numpy as np
import pandas as pd

from analysis import value_spread as vs

TABLE = """Header text
  Value Weight Returns -- Monthly
,Lo 30,Hi 30
192701,  1.00,  2.00

    Sum of BE / Sum of ME
,<= 0,Lo 30,Med 40,Hi 30
  1927, -2.9634,  0.5000,  1.0355,  2.0000
  1928, -99.99,  0.2500,  0.8345,  2.0000

  Value Weight Average of BE / ME
,<= 0,Lo 30,Med 40,Hi 30
  1927, 1, 2, 3, 4
"""


class ParseTest(unittest.TestCase):

    def test_reads_only_the_named_table(self):
        table = vs.parse_annual_table(TABLE, vs.BE_ME_TABLE)
        self.assertEqual(list(table.index), [1927, 1928])
        self.assertAlmostEqual(table.loc[1927, 'Hi 30'], 2.0)
        self.assertTrue(np.isnan(table.loc[1928, '<= 0']))


class SpreadTest(unittest.TestCase):

    def setUp(self):
        self.annual = pd.DataFrame({'Lo 30': [0.5, 0.25], 'Hi 30': [2.0, 2.0]}, index=[1927, 1928])
        self.index = pd.period_range('1927-01', '1928-12', freq='M')

    def test_starts_in_june_with_returns_since_december(self):
        growth = pd.Series(0.0, index=self.index)
        value = pd.Series(0.0, index=self.index)
        growth[pd.Period('1927-03', 'M')] = 0.10  # before formation: still moves the June value
        spread = vs.monthly_spread(self.annual, growth, value)
        self.assertEqual(spread.index[0], pd.Period('1927-06', 'M'))  # nothing known before June
        self.assertAlmostEqual(spread.iloc[0], np.log(4) + np.log(1.10))

    def test_growth_rally_widens_and_next_june_resets(self):
        growth = pd.Series(0.0, index=self.index)
        value = pd.Series(0.0, index=self.index)
        growth[pd.Period('1927-08', 'M')] = 0.20
        value[pd.Period('1927-09', 'M')] = 0.05
        spread = vs.monthly_spread(self.annual, growth, value)
        self.assertAlmostEqual(spread[pd.Period('1927-08', 'M')], np.log(4) + np.log(1.2))
        self.assertAlmostEqual(spread[pd.Period('1927-09', 'M')], np.log(4) + np.log(1.2) - np.log(1.05))
        self.assertAlmostEqual(spread[pd.Period('1928-06', 'M')], np.log(8))  # 1928 returns Jan-Jun are zero


class RotationTest(unittest.TestCase):

    def test_wide_spread_means_less_tilt(self):
        index = pd.period_range('1990-01', periods=120, freq='M')
        rng = np.random.default_rng(1)
        returns = pd.DataFrame({'tech': rng.normal(0.01, 0.06, 120), 'growth': rng.normal(0.01, 0.05, 120),
                                'defensive': rng.normal(0.008, 0.04, 120), 'market': 0.0, 'rf': 0.0}, index=index)
        percentile = pd.Series(np.linspace(0, 1, 120), index=index)
        rows, current, _ = vs.rotation(returns, percentile, 'tech', index[0], pd.Period('1995-01', 'M'), 0.3, 0.5)
        self.assertEqual([r['strategy'] for r in rows], ['fixed', 'smooth', 'thirds'])
        self.assertAlmostEqual(current[0]['weight'], 30.0)  # widest spread: only the core


if __name__ == '__main__':
    unittest.main()
