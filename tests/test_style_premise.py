import math
import unittest

import numpy as np
import pandas as pd

from analysis import style_premise as sp

FRENCH_TEXT = """This file was created using the 202609 CRSP database.
Missing data are indicated by -99.99 or -999.

  Value Weight Returns -- Monthly
,<= 0,Lo 30,Med 40,Hi 30
192607,   12.07,    5.55,    1.93,    1.04
192608,  -99.99,   -2.00,    0.50,    3.00

  Equal Weight Returns -- Monthly
,<= 0,Lo 30,Med 40,Hi 30
192607,   99.00,   99.00,   99.00,   99.00
"""


class FrenchParserTest(unittest.TestCase):

    def test_reads_only_the_first_monthly_table(self):
        df = sp.parse_french_monthly(FRENCH_TEXT)
        self.assertEqual(list(df.columns), ['<= 0', 'Lo 30', 'Med 40', 'Hi 30'])
        self.assertEqual(len(df), 2)
        self.assertAlmostEqual(df.loc[pd.Period('1926-07', 'M'), 'Lo 30'], 0.0555)
        self.assertAlmostEqual(df.loc[pd.Period('1926-08', 'M'), 'Hi 30'], 0.03)

    def test_missing_values_become_nan(self):
        df = sp.parse_french_monthly(FRENCH_TEXT)
        self.assertTrue(math.isnan(df.loc[pd.Period('1926-08', 'M'), '<= 0']))


class ForwardReturnTest(unittest.TestCase):

    def test_sums_the_following_months(self):
        index = pd.period_range('2000-01', periods=5, freq='M')
        r = pd.Series([0.1, 0.2, -0.1, 0.05, 0.0], index=index)
        fwd = sp.forward_log_return(r, 2)
        self.assertAlmostEqual(fwd.iloc[0], math.log(1.2) + math.log(0.9))  # months 2 and 3, not month 1
        self.assertTrue(math.isnan(fwd.iloc[-2]))  # not enough months left


class BearMarketTest(unittest.TestCase):

    def _groups(self, market):
        index = pd.period_range('1950-01', periods=len(market), freq='M')
        flat = [0.0] * len(market)
        return pd.DataFrame({'market': market, 'growth': market, 'value': flat, 'dividend': flat,
                             'tech': flat, 'rf': flat}, index=index)

    def test_finds_peak_and_trough_of_a_deep_decline(self):
        # Up, then down 30% over three months, then back above the old peak.
        market = [0.1, -0.1, -0.1, -0.1357, 0.2, 0.3, 0.0]
        episodes = sp.bear_markets(self._groups(market), recovery=2)
        self.assertEqual(len(episodes), 1)
        e = episodes[0]
        self.assertEqual((e['peak'], e['trough']), ('1950-01', '1950-04'))
        self.assertAlmostEqual(e['market_decline'], (0.9 * 0.9 * 0.8643 - 1) * 100, places=4)
        self.assertAlmostEqual(e['value_decline'], 0.0)
        self.assertAlmostEqual(e['market_recovery'], (1.2 * 1.3 - 1) * 100, places=4)
        self.assertIsNone(e['tech_decline'])  # before 1990

    def test_shallow_dip_is_not_a_bear_market(self):
        self.assertEqual(sp.bear_markets(self._groups([0.1, -0.1, 0.2, 0.0])), [])

    def test_unrecovered_decline_is_reported(self):
        episodes = sp.bear_markets(self._groups([0.1, -0.3, -0.1]), recovery=12)
        self.assertEqual(episodes[0]['trough'], '1950-03')
        self.assertIsNone(episodes[0]['market_recovery'])  # not enough months after the trough


class BucketTest(unittest.TestCase):

    def test_thirds(self):
        labels = sp.bucket(pd.Series([0.0, 0.2, 0.5, 0.7, 1.0]))
        self.assertEqual(list(labels), ['cheap', 'cheap', 'middle', 'expensive', 'expensive'])


class BetaNeutralTest(unittest.TestCase):

    def test_removes_market_exposure(self):
        rng = np.random.default_rng(4)
        index = pd.period_range('1950-01', periods=600, freq='M')
        market = rng.normal(0.007, 0.045, 600)
        groups = pd.DataFrame({'market': market, 'rf': 0.0, 'growth': 1.3 * market + rng.normal(0, 0.01, 600),
                               'value': 0.9 * market + rng.normal(0, 0.01, 600)}, index=index)
        neutral, beta_gap = sp.beta_neutral(groups, 'growth', 'value', index)
        self.assertAlmostEqual(beta_gap, 0.4, delta=0.03)
        self.assertLess(abs(np.corrcoef(neutral, market)[0, 1]), 0.05)


if __name__ == '__main__':
    unittest.main()
