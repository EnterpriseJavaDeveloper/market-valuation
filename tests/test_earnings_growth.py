import unittest

from app.services.earnings_growth import month_key, three_month_annualized, year_over_year


def _series(start, values):
    """{(year, month): value} for consecutive months from start."""
    year, month = start
    out = {}
    for v in values:
        out[(year, month)] = v
        month += 1
        if month == 13:
            year, month = year + 1, 1
    return out


class YearOverYearTest(unittest.TestCase):

    def test_growth_and_three_month_acceleration(self):
        # 16 months: flat 100 for a year, then 110, 115, 120, 125.
        series = _series((2025, 1), [100.0] * 12 + [110.0, 115.0, 120.0, 125.0])
        result = year_over_year(series)
        self.assertAlmostEqual(result[(2026, 1)]['yoy_growth'], 10.0)
        self.assertAlmostEqual(result[(2026, 4)]['yoy_growth'], 25.0)
        # Growth went from 10% (Jan) to 25% (Apr): +15 points of acceleration.
        self.assertAlmostEqual(result[(2026, 4)]['yoy_acceleration'], 15.0)
        # Jan has growth but no growth three months earlier.
        self.assertIsNone(result[(2026, 1)]['yoy_acceleration'])

    def test_first_year_has_no_growth(self):
        result = year_over_year(_series((2025, 1), [100.0] * 13))
        self.assertIsNone(result[(2025, 12)]['yoy_growth'])
        self.assertAlmostEqual(result[(2026, 1)]['yoy_growth'], 0.0)

    def test_deceleration_is_negative(self):
        series = _series((2025, 1), [100.0] * 12 + [130.0, 125.0, 120.0, 115.0])
        self.assertAlmostEqual(year_over_year(series)[(2026, 4)]['yoy_acceleration'], -15.0)

    def test_missing_month_gives_none_not_misaligned_values(self):
        series = _series((2025, 1), [100.0] * 15)
        del series[(2025, 2)]
        self.assertIsNone(year_over_year(series)[(2026, 2)]['yoy_growth'])
        self.assertAlmostEqual(year_over_year(series)[(2026, 3)]['yoy_growth'], 0.0)

    def test_non_positive_earnings_give_none(self):
        series = _series((2008, 1), [10.0] * 12 + [-5.0])
        self.assertIsNone(year_over_year(series)[(2009, 1)]['yoy_growth'])


class ThreeMonthAnnualizedTest(unittest.TestCase):

    def test_annualizes_three_month_growth(self):
        series = _series((2026, 1), [100.0, 101.0, 102.0, 105.0, 108.0])
        result = three_month_annualized(series)
        self.assertAlmostEqual(result[(2026, 4)]['ann3_growth'], (1.05 ** 4 - 1) * 100)
        self.assertAlmostEqual(result[(2026, 5)]['ann3_acceleration'],
                               ((108 / 101) ** 4 - 1) * 100 - (1.05 ** 4 - 1) * 100)
        self.assertIsNone(result[(2026, 3)]['ann3_growth'])
        self.assertIsNone(result[(2026, 4)]['ann3_acceleration'])


class MonthKeyTest(unittest.TestCase):

    def test_both_date_formats(self):
        self.assertEqual(month_key('2026-10-01 00:00:00-06:00'), (2026, 10))
        self.assertEqual(month_key('2026/10/01'), (2026, 10))


if __name__ == '__main__':
    unittest.main()
