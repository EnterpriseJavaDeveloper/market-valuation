"""Would the app's fair-value gap have improved a stock/cash allocation?

The strategy: hold between a minimum (80% by default; --min-stocks) and
100% in stocks and the rest in cash (T-bills), with more stocks when the
fair-value gap says the market is cheap and fewer when it says it is
expensive.

Each month the gap is ranked against its own history up to that month (a
percentile, so no future data), and the stock weight for the following
month is set by a rule:
- smooth: weight = high - (high - low) * percentile
- thirds: high in the cheapest third, the midpoint in the middle third,
  low in the most expensive third

The gap is the scorecard's real-time version: the app's linear or log model
refit each month on data known then, earnings and dividends lagged 3 months.

Benchmarks: a fixed mix holding the same average cash with no timing
(the honest comparison: beating 100% stocks could come just from holding
cash), and 100% stocks. The difference in monthly returns from the fixed
mix is tested with Newey-West and a circular block bootstrap.

A tax-friendly variant never sells: each month's contribution goes to
stocks or cash so as to move toward the rule's target, compared with the
same routing toward the fixed mix, over every 30-year saving window.

Data: Shiller's real total-return price (dividends reinvested, CPI-deflated)
for stocks; Kenneth French's 1-month T-bill rate for cash, deflated by
Shiller's CPI. Shiller prices are monthly averages, which smooths monthly
returns; that affects every strategy alike.

Run:  python -m analysis.allocation_backtest --shiller shiller.xls --out <dir>
"""
import argparse
import io
import json
import os
import zipfile

import numpy as np
import pandas as pd
import requests
import statsmodels.api as sm

from analysis.signal_scorecard import MODELS, _clean, load_shiller, model_gap_real_time

MIN_EQUITY, MAX_EQUITY = 0.80, 1.00   # defaults; run() and --min-stocks take others
MIN_PERCENTILE_HISTORY = 120     # months of gap history before the rule acts
SPLIT = pd.Period('1976-01', 'M')
BOOTSTRAP_BLOCK = 60             # months; keeps market cycles together
BOOTSTRAP_DRAWS = 10_000
SAVING_YEARS = 30
FRENCH_URL = 'https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/F-F_Research_Data_Factors_CSV.zip'

SIGNALS = {'linear_gap': ('Linear fair-value gap', MODELS['linear']),
           'log_gap': ('Log fair-value gap', MODELS['log'])}
RULES = ('smooth', 'thirds')


# ---------------------------------------------------------------- data

def load_t_bill(path=None):
    """Monthly nominal 1-month T-bill return (decimal), from Kenneth French's
    factor file, downloaded unless a saved copy of the zip is given."""
    if path and os.path.exists(path):
        content = open(path, 'rb').read()
    else:
        response = requests.get(FRENCH_URL, headers={'User-Agent': 'Mozilla/5.0'}, timeout=120)
        response.raise_for_status()
        content = response.content
        if path:
            with open(path, 'wb') as f:
                f.write(content)
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        text = z.read(z.namelist()[0]).decode('latin-1')
    rows = {}
    for line in text.splitlines():
        cells = [c.strip() for c in line.split(',')]
        # Monthly rows are YYYYMM; the file's annual section uses YYYY and is skipped.
        if len(cells) == 5 and len(cells[0]) == 6 and cells[0].isdigit():
            rows[pd.Period(f'{cells[0][:4]}-{cells[0][4:]}', 'M')] = float(cells[4]) / 100
    return pd.Series(rows).sort_index()


def monthly_real_returns(df, t_bill):
    """Real monthly returns of stocks (total return) and cash (T-bills)."""
    stocks = df['real_tr_price'] / df['real_tr_price'].shift(1) - 1
    inflation = df['cpi'] / df['cpi'].shift(1)
    cash = (1 + t_bill.reindex(df.index)) / inflation - 1
    return pd.DataFrame({'stocks': stocks, 'cash': cash})


# ---------------------------------------------------------------- rules

def expanding_percentile(signal, min_history=MIN_PERCENTILE_HISTORY):
    """Each month's rank (0-1) among the signal's values up to and including that month."""
    values = signal.dropna()
    ranks = {}
    history = []
    for month, value in values.items():
        history.append(value)
        if len(history) >= min_history:
            ranks[month] = (np.array(history) <= value).mean()
    return pd.Series(ranks).reindex(signal.index)


def stock_weight(percentile, rule, low=MIN_EQUITY, high=MAX_EQUITY):
    if rule == 'smooth':
        return high - (high - low) * percentile
    if rule == 'thirds':
        middle = (low + high) / 2
        return pd.Series(np.select([percentile < 1 / 3, percentile < 2 / 3], [high, middle], low),
                         index=percentile.index).where(percentile.notna())
    raise ValueError(f'unknown rule {rule!r}')


# ---------------------------------------------------------------- backtest

def run_strategy(weights, returns):
    """Monthly real returns of holding weights[t-1] in stocks during month t, rebalanced monthly."""
    held = weights.shift(1)
    portfolio = held * returns['stocks'] + (1 - held) * returns['cash']
    # Turnover: distance from where last month's mix drifted to and this month's target.
    drifted = held * (1 + returns['stocks']) / (1 + portfolio)
    turnover = (weights - drifted).abs()
    return pd.DataFrame({'return': portfolio, 'weight': held, 'turnover': turnover})


def max_drawdown(returns):
    wealth = (1 + returns).cumprod()
    return float((wealth / wealth.cummax() - 1).min())


def stats_for(result, cash, low=MIN_EQUITY):
    r = result['return']
    years = len(r) / 12
    excess = r - cash.reindex(r.index)
    vol = r.std() * np.sqrt(12)
    return {'annual_real_return': float((1 + r).prod() ** (1 / years) - 1) * 100,
            'volatility': float(vol) * 100,
            'sharpe': float(excess.mean() * 12 / vol),
            'max_drawdown': max_drawdown(r) * 100,
            'average_stock_weight': float(result['weight'].mean()) * 100,
            'months_at_minimum': float((result['weight'] <= low + 1e-9).mean()) * 100,
            'turnover_per_year': float(result['turnover'].mean() * 12) * 100}


def block_bootstrap_p(diff, block=BOOTSTRAP_BLOCK, draws=BOOTSTRAP_DRAWS, seed=0):
    """Two-sided p-value that the mean of diff is zero, by circular block bootstrap of the centred series."""
    x = diff.values - diff.values.mean()
    n = len(x)
    rng = np.random.default_rng(seed)
    blocks = int(np.ceil(n / block))
    starts = rng.integers(0, n, size=(draws, blocks))
    idx = (starts[:, :, None] + np.arange(block)[None, None, :]).reshape(draws, -1)[:, :n] % n
    means = x[idx].mean(axis=1)
    return float((np.abs(means) >= abs(diff.values.mean())).mean())


def compare(strategy, benchmark):
    """Strategy minus benchmark: annualized return gap, its significance, by period."""
    diff = (strategy['return'] - benchmark['return']).dropna()
    out = {'excess_return': float(diff.mean() * 12) * 100,
           't_nw': _mean_t(diff),
           'bootstrap_p': block_bootstrap_p(diff)}
    for label, part in (('before_1976', diff[diff.index < SPLIT]), ('since_1976', diff[diff.index >= SPLIT])):
        out[f'excess_return_{label}'] = float(part.mean() * 12) * 100 if len(part) else None
        out[f't_{label}'] = _mean_t(part)
    return out


def _mean_t(series):
    """Newey-West t-stat of a series' mean (12 lags); None without enough data or variation."""
    if len(series) < 24 or series.std() == 0:
        return None
    fit = sm.OLS(series.values, np.ones(len(series))).fit(cov_type='HAC', cov_kwds={'maxlags': 12})
    return float(fit.tvalues[0])


def contributions_only(target, returns, fixed, years=SAVING_YEARS):
    """Over every `years`-long saving window (starting each January), invest 1 (real) a month,
    sending it to stocks or cash to move toward the target weight, never selling.
    Returns each window's final wealth relative to doing the same toward the fixed mix."""
    months = years * 12
    data = pd.DataFrame({'target': target.shift(1), 'stocks': returns['stocks'], 'cash': returns['cash']}).dropna()
    rows = []
    for start in [m for m in data.index if m.month == 1]:
        window = data[(data.index >= start) & (data.index < start + months)]
        if len(window) < months:
            break
        rows.append({'start': str(start.year),
                     'relative_wealth': _route(window, window['target']) / _route(window, fixed) - 1})
    return pd.DataFrame(rows)


def _route(window, target):
    stocks = cash = 0.0
    targets = target if isinstance(target, pd.Series) else pd.Series(target, index=window.index)
    for month, row in window.iterrows():
        stocks *= 1 + row['stocks']
        cash *= 1 + row['cash']
        total = stocks + cash + 1.0
        to_stocks = min(max(targets[month] * total - stocks, 0.0), 1.0)
        stocks += to_stocks
        cash += 1.0 - to_stocks
    return stocks + cash


# ---------------------------------------------------------------- run

def rule_label(rule, low, high=MAX_EQUITY):
    if rule == 'smooth':
        return 'smooth'
    return f'thirds ({high:.0%} / {(low + high) / 2:.0%} / {low:.0%})'


def run(shiller_path, t_bill_path=None, low=MIN_EQUITY, high=MAX_EQUITY):
    """Backtest stock weights between `low` and `high`, against a fixed mix at their midpoint."""
    fixed_mix = (low + high) / 2
    df = load_shiller(shiller_path)
    returns = monthly_real_returns(df, load_t_bill(t_bill_path))
    start = max(returns['cash'].first_valid_index(), returns['stocks'].first_valid_index())
    end = returns.dropna().index[-1]

    weights = {}
    for key, (_, model) in SIGNALS.items():
        percentile = expanding_percentile(model_gap_real_time(df, model))
        for rule in RULES:
            weights[(key, rule)] = stock_weight(percentile, rule, low, high)
    common_start = max(start, *[w.shift(1).first_valid_index() for w in weights.values()])
    period = returns[(returns.index >= common_start) & (returns.index <= end)]

    def strategy(weight):
        return run_strategy(weight.reindex(df.index), returns).loc[period.index]

    fixed = strategy(pd.Series(fixed_mix, index=df.index))
    all_stocks = strategy(pd.Series(1.0, index=df.index))

    summary = [{'strategy': 'fixed_mix', 'label': f'Fixed {fixed_mix:.0%} stocks (benchmark)', 'signal': None, 'rule': None,
                **stats_for(fixed, period['cash'], low)},
               {'strategy': 'all_stocks', 'label': '100% stocks', 'signal': None, 'rule': None,
                **stats_for(all_stocks, period['cash'], low), **compare(all_stocks, fixed)}]
    relative = []
    contributions = []
    current = []
    for (key, rule), weight in weights.items():
        result = strategy(weight)
        name = f'{key}_{rule}'
        summary.append({'strategy': name, 'label': f'{SIGNALS[key][0]}, {rule_label(rule, low, high)}',
                        'signal': key, 'rule': rule, **stats_for(result, period['cash'], low), **compare(result, fixed)})
        ratio = (1 + result['return']).cumprod() / (1 + fixed['return']).cumprod()
        relative += [{'month': str(m), 'strategy': name, 'relative_wealth': round(float(v), 5)} for m, v in ratio.items()]
        windows = contributions_only(weight, returns.loc[period.index], fixed_mix)
        contributions.append({'strategy': name, 'label': summary[-1]['label'], 'windows': int(len(windows)),
                              'first_start': windows['start'].iloc[0], 'last_start': windows['start'].iloc[-1],
                              'share_ahead': float((windows['relative_wealth'] > 0).mean()) * 100,
                              'median': float(windows['relative_wealth'].median()) * 100,
                              'p10': float(windows['relative_wealth'].quantile(0.1)) * 100,
                              'p90': float(windows['relative_wealth'].quantile(0.9)) * 100})
        latest = weight.dropna()
        current.append({'strategy': name, 'label': summary[-1]['label'], 'as_of': str(latest.index[-1]),
                        'stock_weight': float(latest.iloc[-1]) * 100})
    ratio = (1 + all_stocks['return']).cumprod() / (1 + fixed['return']).cumprod()
    relative += [{'month': str(m), 'strategy': 'all_stocks', 'relative_wealth': round(float(v), 5)} for m, v in ratio.items()]
    return {'summary': summary, 'relative': relative, 'contributions': contributions, 'current': current,
            'period': f'{period.index[0]} to {period.index[-1]}', 'low': low, 'high': high, 'fixed_mix': fixed_mix}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--shiller', required=True, help='path to Shiller ie_data.xls')
    parser.add_argument('--t-bill', help="path to a saved copy of Kenneth French's factor zip (downloaded if missing)")
    parser.add_argument('--min-stocks', type=float, default=MIN_EQUITY,
                        help=f'lowest stock share the rules hold, 0-1 (default {MIN_EQUITY}); the highest is 100%%')
    parser.add_argument('--out', help='directory for result JSON files')
    args = parser.parse_args(argv)
    if not 0 <= args.min_stocks < MAX_EQUITY:
        parser.error(f'--min-stocks must be from 0 to below {MAX_EQUITY}')
    result = run(args.shiller, args.t_bill, low=args.min_stocks)

    print(f"Period {result['period']}. Stocks between {result['low']:.0%} and {result['high']:.0%}; "
          f"benchmark: fixed {result['fixed_mix']:.0%} stocks, rebalanced monthly.\n")
    print(f"{'strategy':<44}{'real ret':>9}{'vol':>7}{'Sharpe':>8}{'max DD':>8}{'avg stk':>8}{'turn/yr':>8}"
          f"{'vs fixed':>9}{'t_NW':>7}{'boot p':>8}{'<1976':>7}{'>=1976':>7}")
    for s in result['summary']:
        vs = (f"{s['excess_return']:+9.2f}{s['t_nw']:7.2f}{s['bootstrap_p']:8.3f}"
              f"{s['excess_return_before_1976']:+7.2f}{s['excess_return_since_1976']:+7.2f}") if 'excess_return' in s else ''
        print(f"{s['label']:<44}{s['annual_real_return']:9.2f}{s['volatility']:7.2f}{s['sharpe']:8.2f}"
              f"{s['max_drawdown']:8.1f}{s['average_stock_weight']:8.1f}{s['turnover_per_year']:8.1f}{vs}")
    print(f"\nContributions only, never selling ({SAVING_YEARS}-year windows vs routing toward the fixed mix):")
    for c in result['contributions']:
        print(f"  {c['label']:<44} {c['windows']} windows ({c['first_start']}-{c['last_start']}): ahead in "
              f"{c['share_ahead']:.0f}%, median {c['median']:+.2f}%, 10th-90th pct {c['p10']:+.2f}% to {c['p90']:+.2f}%")
    print("\nWhat each rule would hold now:")
    for c in result['current']:
        print(f"  {c['label']:<44} {c['as_of']}: {c['stock_weight']:.0f}% stocks")

    if args.out:
        os.makedirs(args.out, exist_ok=True)
        meta = [{'label': 'allocation_backtest.py', 'value': open(__file__, encoding='utf-8').read(),
                 'type': 'code', 'lang': 'python'},
                {'label': 'Input', 'value': f"Shiller ie_data.xls; Kenneth French 1-month T-bill rate; {result['period']}; "
                                            f"stocks {result['low']:.0%}-{result['high']:.0%}"}]
        for name in ('summary', 'relative', 'contributions', 'current'):
            with open(os.path.join(args.out, f'allocation_{name}.json'), 'w') as f:
                json.dump({'rows': _clean(result[name]), 'meta': meta}, f, allow_nan=False)
    return result


if __name__ == '__main__':
    main()
