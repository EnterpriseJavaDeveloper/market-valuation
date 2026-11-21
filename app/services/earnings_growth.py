"""Earnings growth and its acceleration from a monthly earnings series.

Growth is in percent. Acceleration is the change in a growth rate, in
percentage points: growth going from 20% to 25% is +5 points of
acceleration; from 25% to 20% is -5 (deceleration).

Two measures:
- year over year: growth vs the same month a year earlier; acceleration is
  the change in that growth over the last 3 months. Smooth, standard.
- 3-month annualized: growth over the last 3 months, compounded to a yearly
  rate; acceleration is the change vs the previous month. Reacts faster,
  noisier around earnings seasons.

Months are matched by calendar month, so a gap in the series gives None
for whatever needs the missing month rather than misaligned values.
"""


def year_over_year(series):
    """{month: {'yoy_growth', 'yoy_acceleration'}} for a {month: eps} series.

    month is a (year, month) tuple; values are None where data is missing
    or not positive.
    """
    growth = {m: _growth(series.get(m), series.get(_shift(m, -12))) for m in series}
    return {m: {'yoy_growth': growth[m],
                'yoy_acceleration': _change(growth[m], growth.get(_shift(m, -3)))}
            for m in series}


def three_month_annualized(series):
    """{month: {'ann3_growth', 'ann3_acceleration'}} for a {month: eps} series."""
    growth = {m: _growth(series.get(m), series.get(_shift(m, -3)), periods_per_year=4) for m in series}
    return {m: {'ann3_growth': growth[m],
                'ann3_acceleration': _change(growth[m], growth.get(_shift(m, -1)))}
            for m in series}


def _growth(now, before, periods_per_year=1):
    if now is None or before is None or now <= 0 or before <= 0:
        return None
    return ((now / before) ** periods_per_year - 1) * 100


def _change(now, before):
    if now is None or before is None:
        return None
    return now - before


def _shift(month, months):
    year, m = month
    index = year * 12 + (m - 1) + months
    return index // 12, index % 12 + 1


def month_key(text):
    """(year, month) from '2026-10-01 ...' or '2026/10/01'."""
    return int(text[0:4]), int(text[5:7])
