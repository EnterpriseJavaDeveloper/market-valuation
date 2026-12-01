"""Two ways the fair-value gap might still add return, tested together with
rules fixed before any result was seen.

#2 Gap plus trend (stocks vs T-bills, 80-100% stocks). Valuation says where
prices should go but not when; a trend filter waits for prices to turn.
- trend: 80% stocks when the real total-return index is below its 10-month
  average at month end, 100% otherwise (trend on its own, for reference).
- gap + trend: 80% only when the gap ranks in its most expensive third AND
  the trend is down; 100% otherwise.
Each is compared with a fixed mix at its own average stock weight, so any
edge comes from timing, not from holding more or less cash.

#4 Steering new contributions (Roth saving, never selling). Each month 1
(real) is invested. Benchmark: invest it in stocks right away.
- park while expensive: while the gap ranks in its expensive third, new
  money goes to T-bills; when it leaves that third, the parked cash moves
  into stocks.
- park while expensive and trending down: the same, only when both hold.
The parked money's edge is the return of T-bills minus stocks in the months
it is parked. That monthly series is tested (Newey-West, block bootstrap);
final wealth over 30-year saving windows shows what it means in dollars.

Both gap models (log and linear), real-time percentiles (allocation_backtest).
Seven tests in all, so the bar is a gain with bootstrap p < 0.05 / 7 and t >= 3.

Returns and the trend use Kenneth French's month-end market and T-bill
returns, deflated by Shiller's CPI. Shiller's prices are monthly averages,
which build in momentum that a trend rule picks up as a false edge (with
them, trend alone showed t 3.3; with month-end returns, about 1).

Run:  python -m analysis.trend_contributions --shiller shiller.xls --cache <dir> [--out <dir>]
"""
import argparse
import json
import os

import pandas as pd

from analysis.allocation_backtest import (SAVING_YEARS, SIGNALS, _mean_t, block_bootstrap_p, compare,
                                          expanding_percentile, run_strategy, stats_for)
from analysis.signal_scorecard import _clean, load_shiller, model_gap_real_time
from analysis.style_premise import load_groups

LOW, HIGH = 0.80, 1.00
TREND_MONTHS = 10
EXPENSIVE = 2 / 3
TESTS = 7
ALPHA = 0.05 / TESTS
T_BAR = 3.0


# ---------------------------------------------------------------- signals

def flag(condition, known):
    """A 1.0 / 0.0 indicator, NaN where its inputs are not yet known."""
    return condition.astype(float).where(known)


def downtrend(price, months=TREND_MONTHS):
    """1 when the month-end price is below its trailing `months`-month average (NaN before that)."""
    average = price.rolling(months, min_periods=months).mean()
    return flag(price < average, average.notna() & price.notna())


def expensive_flag(percentile, cutoff=EXPENSIVE):
    return flag(percentile > cutoff, percentile.notna())


def both(a, b):
    """1 when both indicators are 1, NaN until both are known."""
    return flag((a == 1) & (b == 1), a.notna() & b.notna())


def weight_from(low_flag, low=LOW, high=HIGH):
    """Stock weight: `low` where the flag is 1, `high` where it is 0."""
    return high - (high - low) * low_flag


def month_end_returns(market, rf, cpi):
    """Real monthly returns of the market and T-bills (French, month end), deflated by CPI."""
    inflation = (cpi / cpi.shift(1)).reindex(market.index)
    return pd.DataFrame({'stocks': (1 + market) / inflation - 1, 'cash': (1 + rf) / inflation - 1}).dropna()


# ---------------------------------------------------------------- contributions

def parked_edge(park, returns):
    """Monthly return of parked money relative to stocks: cash - stocks in months it is parked, else 0."""
    held = park.shift(1).reindex(returns.index)
    edge = (returns['cash'] - returns['stocks']).where(held == 1, 0.0)
    return edge.where(held.notna())


def save(window, park):
    """Final wealth of investing 1 a month, parking it in cash while `park` (decided the month before)
    is true and moving all parked cash into stocks once it is not."""
    stocks = cash = 0.0
    for month, row in window.iterrows():
        stocks *= 1 + row['stocks']
        cash *= 1 + row['cash']
        if park[month]:
            cash += 1.0
        else:
            stocks += cash + 1.0
            cash = 0.0
    return stocks + cash


def saving_windows(park, returns, years=SAVING_YEARS):
    """Each `years`-year window starting in January: final wealth relative to investing right away."""
    months = years * 12
    data = pd.DataFrame({'park': park.shift(1), 'stocks': returns['stocks'], 'cash': returns['cash']}).dropna()
    data['park'] = data['park'] == 1
    never = pd.Series(False, index=data.index)
    rows = []
    for start in [m for m in data.index if m.month == 1]:
        window = data[(data.index >= start) & (data.index < start + months)]
        if len(window) < months:
            break
        rows.append({'start': start.year, 'relative_wealth': save(window, data['park']) / save(window, never) - 1})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- run

def verdict(p, t):
    """Passes only with a significant gain; a significant loss also fails."""
    return 'passes' if p < ALPHA and t is not None and t >= T_BAR else 'fails'


def run(shiller_path, cache_dir=None):
    df = load_shiller(shiller_path)
    groups = load_groups(cache_dir)
    returns = month_end_returns(groups['market'], groups['rf'], df['cpi'])
    down = downtrend((1 + returns['stocks']).cumprod())
    expensive = {key: expensive_flag(expanding_percentile(model_gap_real_time(df, model))).reindex(returns.index)
                 for key, (_, model) in SIGNALS.items()}

    weights = {'trend': ('Trend alone', weight_from(down))}
    for key, (name, _) in SIGNALS.items():
        weights[f'{key}_trend'] = (f'{name} + trend', weight_from(both(expensive[key], down)))
    # Every rule and both contribution tests start once all signals are known.
    start = max(returns.dropna().index[0], *[w.shift(1).first_valid_index() for _, w in weights.values()],
                *[e.shift(1).first_valid_index() for e in expensive.values()])
    period = returns.dropna().index
    period = period[period >= start]

    allocation = []
    for key, (label, weight) in weights.items():
        result = run_strategy(weight, returns).loc[period]
        average = float(result['weight'].mean())
        fixed = run_strategy(pd.Series(average, index=returns.index), returns).loc[period]
        cmp = compare(result, fixed)
        allocation.append({'strategy': key, 'label': label, **stats_for(result, returns['cash'], LOW),
                           'fixed_weight': average * 100, **cmp, 'verdict': verdict(cmp['bootstrap_p'], cmp['t_nw']),
                           'now': float(weight.dropna().iloc[-1]) * 100, 'as_of': str(weight.dropna().index[-1])})

    contributions = []
    for key, (name, _) in SIGNALS.items():
        for suffix, label, park in (('park', f'{name}: park while expensive', expensive[key]),
                                    ('park_trend', f'{name}: park while expensive and trending down',
                                     both(expensive[key], down))):
            edge = parked_edge(park, returns).loc[period]
            parked_months = edge[park.shift(1).reindex(period) == 1]
            t = _mean_t(edge)
            p = block_bootstrap_p(edge)
            windows = saving_windows(park.reindex(period), returns.loc[period])
            contributions.append({
                'strategy': f'{key}_{suffix}', 'label': label,
                'share_months_parked': float(len(parked_months) / len(edge)) * 100,
                'parked_edge_per_year': float(parked_months.mean() * 12) * 100 if len(parked_months) else None,
                'edge_per_year_all_months': float(edge.mean() * 12) * 100, 't_nw': t, 'bootstrap_p': p,
                'verdict': verdict(p, t), 'windows': int(len(windows)),
                'share_ahead': float((windows['relative_wealth'] > 0).mean()) * 100,
                'median': float(windows['relative_wealth'].median()) * 100,
                'p10': float(windows['relative_wealth'].quantile(0.1)) * 100,
                'p90': float(windows['relative_wealth'].quantile(0.9)) * 100,
                'parked_now': bool(park.dropna().iloc[-1]), 'as_of': str(park.dropna().index[-1])})
    return {'allocation': allocation, 'contributions': contributions,
            'period': f'{period[0]} to {period[-1]}', 'downtrend_now': bool(down.dropna().iloc[-1]),
            'downtrend_as_of': str(down.dropna().index[-1])}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--shiller', required=True, help='path to Shiller ie_data.xls')
    parser.add_argument('--cache', help='directory to keep the downloaded French files in')
    parser.add_argument('--out', help='directory for result JSON files')
    args = parser.parse_args(argv)
    result = run(args.shiller, args.cache)

    print(f"Period {result['period']}, month-end returns. Pass bar: a gain with bootstrap p < {ALPHA:.4f} "
          f"and t >= {T_BAR:.0f} ({TESTS} tests).\n")
    print(f"#2 Gap + trend, stocks {LOW:.0%}-{HIGH:.0%} vs T-bills; benchmark: fixed mix at the same average weight.")
    print(f"{'strategy':<34}{'real ret':>9}{'vol':>7}{'max DD':>8}{'avg stk':>8}{'turn/yr':>8}{'vs fixed':>9}"
          f"{'t_NW':>7}{'boot p':>8}{'<1976':>7}{'>=1976':>7}  verdict  now")
    for s in result['allocation']:
        print(f"{s['label']:<34}{s['annual_real_return']:9.2f}{s['volatility']:7.2f}{s['max_drawdown']:8.1f}"
              f"{s['average_stock_weight']:8.1f}{s['turnover_per_year']:8.1f}{s['excess_return']:+9.2f}"
              f"{s['t_nw']:7.2f}{s['bootstrap_p']:8.3f}{s['excess_return_before_1976']:+7.2f}"
              f"{s['excess_return_since_1976']:+7.2f}  {s['verdict']:<8} {s['now']:.0f}% ({s['as_of']})")

    print(f"\n#4 Steering contributions; benchmark: invest every contribution right away.")
    print(f"{'rule':<56}{'parked':>7}{'edge/yr':>9}{'t_NW':>7}{'boot p':>8}  verdict  {SAVING_YEARS}-yr windows")
    for c in result['contributions']:
        edge = c['parked_edge_per_year']
        print(f"{c['label']:<56}{c['share_months_parked']:6.0f}%{(edge if edge is not None else float('nan')):+9.2f}"
              f"{(c['t_nw'] or float('nan')):7.2f}{c['bootstrap_p']:8.3f}  {c['verdict']:<8} "
              f"ahead {c['share_ahead']:.0f}% of {c['windows']}, median {c['median']:+.1f}%, "
              f"10th-90th {c['p10']:+.1f}% to {c['p90']:+.1f}%; parked now: {'yes' if c['parked_now'] else 'no'}")
    print(f"\n'edge/yr' is T-bills minus stocks while parked (positive = parking helped). "
          f"Downtrend now ({result['downtrend_as_of']}): {'yes' if result['downtrend_now'] else 'no'}.")

    if args.out:
        os.makedirs(args.out, exist_ok=True)
        meta = [{'label': 'trend_contributions.py', 'value': open(__file__, encoding='utf-8').read(), 'type': 'code',
                 'lang': 'python'}, {'label': 'Input', 'value': f"Shiller gap and CPI; French month-end market and T-bills; {result['period']}"}]
        for name in ('allocation', 'contributions'):
            with open(os.path.join(args.out, f'trend_{name}.json'), 'w') as f:
                json.dump({'rows': _clean(result[name]), 'meta': meta}, f, allow_nan=False)
    return result


if __name__ == '__main__':
    main()
