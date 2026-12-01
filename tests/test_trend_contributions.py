import math
import unittest

import pandas as pd

from analysis import trend_contributions as tc


def months(n, start='1990-01'):
    return pd.period_range(start, periods=n, freq='M')


class SignalTest(unittest.TestCase):

    def test_downtrend_needs_full_history_and_compares_with_average(self):
        index = months(12)
        price = pd.Series([10.0] * 10 + [5.0, 20.0], index=index)
        down = tc.downtrend(price)
        self.assertTrue(down.iloc[:9].isna().all())
        self.assertEqual(down.iloc[9], 0.0)   # equal to its average: not down
        self.assertEqual(down.iloc[10], 1.0)  # below
        self.assertEqual(down.iloc[11], 0.0)  # above

    def test_both_is_unknown_until_both_are_known(self):
        a = pd.Series([float('nan'), 1.0, 1.0, 0.0])
        b = pd.Series([1.0, float('nan'), 1.0, 1.0])
        out = tc.both(a, b)
        self.assertTrue(math.isnan(out[0]) and math.isnan(out[1]))
        self.assertEqual(list(out[2:]), [1.0, 0.0])

    def test_weight_is_low_only_when_flagged(self):
        self.assertEqual(list(tc.weight_from(pd.Series([1.0, 0.0]))), [0.8, 1.0])

    def test_expensive_is_top_third(self):
        out = tc.expensive_flag(pd.Series([0.5, 0.7, float('nan')]))
        self.assertEqual(list(out[:2]), [0.0, 1.0])
        self.assertTrue(math.isnan(out[2]))


class ReturnsTest(unittest.TestCase):

    def test_month_end_returns_are_deflated(self):
        index = months(2)
        out = tc.month_end_returns(pd.Series([0.0, 0.05], index=index), pd.Series([0.0, 0.003], index=index),
                                   pd.Series([100.0, 101.0], index=index))
        self.assertEqual(len(out), 1)  # the first month has no inflation figure
        self.assertAlmostEqual(out['stocks'].iloc[0], 1.05 / 1.01 - 1)
        self.assertAlmostEqual(out['cash'].iloc[0], 1.003 / 1.01 - 1)


class ContributionTest(unittest.TestCase):

    def setUp(self):
        index = months(4)
        self.returns = pd.DataFrame({'stocks': [0.0, -0.10, 0.20, 0.0], 'cash': [0.0, 0.01, 0.01, 0.0]}, index=index)
        self.park = pd.Series([1.0, 0.0, 0.0, 0.0], index=index)

    def test_edge_counts_only_parked_months_using_last_months_decision(self):
        edge = tc.parked_edge(self.park, self.returns)
        self.assertTrue(math.isnan(edge.iloc[0]))
        self.assertAlmostEqual(edge.iloc[1], 0.11)  # parked during the -10% month
        self.assertEqual(list(edge.iloc[2:]), [0.0, 0.0])

    def test_parked_cash_moves_into_stocks_when_the_signal_clears(self):
        window = pd.DataFrame({'stocks': [0.0, -0.5, 0.0], 'cash': [0.0, 0.0, 0.0]}, index=months(3))
        park = pd.Series([True, False, False], index=window.index)
        # Month 1: 1 parked. Month 2: stocks halve (nothing in them), then 1 + 1 parked go in. Month 3: +1.
        self.assertAlmostEqual(tc.save(window, park), 3.0)
        never = pd.Series(False, index=window.index)
        self.assertAlmostEqual(tc.save(window, never), 0.5 + 1 + 1)

    def test_verdict_needs_both_bars(self):
        self.assertEqual(tc.verdict(0.001, 3.5), 'passes')
        self.assertEqual(tc.verdict(0.001, 2.5), 'fails')
        self.assertEqual(tc.verdict(0.02, 4.0), 'fails')
        self.assertEqual(tc.verdict(0.001, -4.0), 'fails')  # significantly worse is not a pass


if __name__ == '__main__':
    unittest.main()
