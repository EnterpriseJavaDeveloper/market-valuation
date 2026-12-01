"""Does the value spread (how expensive growth stocks are relative to value
stocks) tell when to hold more tech or growth and when to rotate into value
and dividend stocks?

The value spread is log(BE/ME of value) - log(BE/ME of growth), using the
highest and lowest 30% book-to-market portfolios. A wide spread means growth
is priced far above value; a narrow one means growth is relatively cheap.
Unlike the market's fair-value gap, it measures the relative pricing a style
rotation depends on, and it goes back to 1927.

Construction (real time, no future data):
- French's annual "Sum of BE / Sum of ME" for year Y uses book equity from
  fiscal year Y-1 and market equity at December Y-1; it is taken as known at
  the end of June Y, when the portfolios are formed.
- Each later month it is rolled forward with the two portfolios' relative
  returns (market equity moves with price; book equity is held fixed) until
  the next June.
- Its percentile is ranked against its own history up to that month
  (allocation_backtest.expanding_percentile, 10 years minimum).

Tests:
1. Prediction: the spread percentile against the next 1, 3 and 5 years of
   relative returns (growth or tech minus value or dividend), raw and with
   market exposure removed, with Newey-West t-stats (style_premise).
2. Rotation: tilt toward tech (from 1990) or growth (from 1937) when the
   spread is narrow, toward 50/50 value and high dividend when it is wide,
   against a fixed blend at the same average weight. Roth accounts, so no tax.

Relative returns use total returns, so the rolled-forward spread drifts by
the two portfolios' dividend yield difference within a year (a few percent,
small against the spread's range).

Run:  python -m analysis.value_spread --shiller shiller.xls --cache <dir> [--core 0.3 --max 0.5] [--out <dir>]
"""
import argparse
import io
import json
import os
import zipfile

import numpy as np
import pandas as pd

from analysis.allocation_backtest import RULES, compare, expanding_percentile, run_strategy, stats_for, stock_weight
from analysis.signal_scorecard import _clean, load_shiller
from analysis.style_premise import TECH_START, conditional_rows, french_zip, load_groups
from analysis.style_rotation import CORE, MAX_TECH, rule_label

BE_ME_FILE = 'Portfolios_Formed_on_BE-ME_CSV.zip'
BE_ME_TABLE = 'Sum of BE / Sum of ME'
FORMATION_MONTH = 6  # portfolios formed at the end of June
GROWTH_START = pd.Period('1937-07', 'M')  # first month with 10 years of spread history
LONG_SPLIT = pd.Period('1976-01', 'M')
TECH_SPLIT = pd.Period('2008-01', 'M')


# ---------------------------------------------------------------- data

def parse_annual_table(text, title):
    """An annual table of a French file (e.g. 'Sum of BE / Sum of ME'), indexed by year."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == title) + 1
    columns = [c.strip() for c in lines[start].split(',')[1:]]
    rows = {}
    for line in lines[start + 1:]:
        cells = [c.strip() for c in line.split(',')]
        if not (len(cells[0]) == 4 and cells[0].isdigit()):
            break
        rows[int(cells[0])] = [float(c) for c in cells[1:len(columns) + 1]]
    df = pd.DataFrame.from_dict(rows, orient='index', columns=columns)
    return df.mask(df <= -99)


def load_be_me(cache_dir=None):
    with zipfile.ZipFile(io.BytesIO(french_zip(BE_ME_FILE, cache_dir))) as z:
        text = z.read(z.namelist()[0]).decode('latin-1')
    return parse_annual_table(text, BE_ME_TABLE)[['Lo 30', 'Hi 30']]


def monthly_spread(annual, growth_returns, value_returns):
    """The value spread each month, known at that month's end.

    At June of year Y it is the year's annual spread moved forward by the
    January-June relative returns (its market equity is from December Y-1);
    later months add each month's relative return until the next June.
    """
    base = np.log(annual['Hi 30']) - np.log(annual['Lo 30'])
    # With book equity fixed, log(BE/ME) falls by each portfolio's log return, so the spread
    # log(value BE/ME) - log(growth BE/ME) widens by growth's log return minus value's.
    relative = (np.log1p(growth_returns) - np.log1p(value_returns)).dropna()
    out = {}
    current = None
    for month, r in relative.items():
        if month.month == FORMATION_MONTH and month.year in base.index and pd.notna(base[month.year]):
            since_december = relative[(relative.index > pd.Period(f'{month.year - 1}-12', 'M')) &
                                      (relative.index <= month)]
            current = base[month.year] + since_december.sum()
        elif current is not None:
            current += r
        if current is not None:
            out[month] = current
    return pd.Series(out, dtype=float)


def real_returns(groups, cpi):
    inflation = (cpi / cpi.shift(1)).reindex(groups.index)
    nominal = pd.DataFrame({'tech': groups['tech'], 'growth': groups['growth'],
                            'defensive': (groups['value'] + groups['dividend']) / 2,
                            'market': groups['market'], 'rf': groups['rf']})
    return nominal.add(1).div(inflation, axis=0).sub(1)


# ---------------------------------------------------------------- tests

def rotation(returns, percentile, asset, start, split, core, max_tilt):
    """Backtest tilting toward `asset` when the spread is narrow, against a fixed blend."""
    pair = pd.DataFrame({'stocks': returns[asset], 'cash': returns['defensive']})
    period = returns[[asset, 'defensive']].dropna().index
    period = period[period >= start]
    fixed_weight = (core + max_tilt) / 2

    def strategy(weight):
        return run_strategy(weight.reindex(returns.index), pair).loc[period]

    fixed = strategy(pd.Series(fixed_weight, index=returns.index))
    rows = [{'asset': asset, 'strategy': 'fixed', 'label': f'Fixed {fixed_weight:.0%} {asset}',
             **stats_for(fixed, returns['rf'], core)}]
    current = []
    for rule in RULES:
        weight = stock_weight(percentile, rule, core, max_tilt)
        result = strategy(weight)
        cmp = compare(result, fixed)
        diff = (result['return'] - fixed['return']).dropna()
        early, late = diff[diff.index < split], diff[diff.index >= split]
        for key in ('excess_return_before_1976', 'excess_return_since_1976', 't_before_1976', 't_since_1976'):
            cmp.pop(key, None)
        label = f"Value spread, {rule_label(rule, core, max_tilt).replace('tech', asset)}"
        rows.append({'asset': asset, 'strategy': rule, 'label': label, **stats_for(result, returns['rf'], core),
                     **cmp, 'excess_first_half': float(early.mean() * 12) * 100,
                     'excess_second_half': float(late.mean() * 12) * 100,
                     'halves': f'{period[0].year}-{split.year - 1} | {split.year}-'})
        latest = weight.dropna()
        current.append({'asset': asset, 'rule': rule, 'as_of': str(latest.index[-1]),
                        'weight': float(latest.iloc[-1]) * 100})
    for row in rows:
        row['average_weight'] = row.pop('average_stock_weight')
    return rows, current, f'{period[0]} to {period[-1]}'


def run(shiller_path, cache_dir=None, core=CORE, max_tilt=MAX_TECH):
    groups = load_groups(cache_dir)
    spread = monthly_spread(load_be_me(cache_dir), groups['growth'], groups['value'])
    percentile = expanding_percentile(spread)
    df = load_shiller(shiller_path)
    returns = real_returns(groups, df['cpi'])

    prediction = conditional_rows(groups, {'value_spread': percentile})
    tech_rows, tech_now, tech_period = rotation(returns, percentile, 'tech', TECH_START, TECH_SPLIT, core, max_tilt)
    growth_rows, growth_now, growth_period = rotation(returns, percentile, 'growth', GROWTH_START, LONG_SPLIT,
                                                     core, max_tilt)
    latest = spread.dropna()
    return {'prediction': prediction, 'rotation': tech_rows + growth_rows, 'current': tech_now + growth_now,
            'periods': {'tech': tech_period, 'growth': growth_period},
            'spread': [{'month': str(m), 'spread': float(v), 'percentile': None if pd.isna(percentile.get(m))
                        else float(percentile[m])} for m, v in latest.items()],
            'latest': {'month': str(latest.index[-1]), 'spread': float(latest.iloc[-1]),
                       'percentile': float(percentile.dropna().iloc[-1]) * 100},
            'core': core, 'max': max_tilt}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--shiller', required=True, help='path to Shiller ie_data.xls (for CPI)')
    parser.add_argument('--cache', help='directory to keep the downloaded French files in')
    parser.add_argument('--core', type=float, default=CORE, help=f'tech/growth share always held (default {CORE})')
    parser.add_argument('--max', type=float, default=MAX_TECH, help=f'share when the spread is narrowest (default {MAX_TECH})')
    parser.add_argument('--out', help='directory for result JSON files')
    args = parser.parse_args(argv)
    if not 0 <= args.core < args.max <= 1:
        parser.error('need 0 <= --core < --max <= 1')
    result = run(args.shiller, args.cache, args.core, args.max)
    latest = result['latest']
    print(f"Value spread {latest['month']}: {latest['spread']:.2f} (log), percentile {latest['percentile']:.0f} "
          f"(high = growth expensive relative to value).\n")

    print('1. Prediction: annualized relative log return (%) after narrow / middle / wide spreads.')
    print('   A useful signal has a negative slope: growth/tech does worse after wide spreads.')
    for adjustment in ('raw', 'beta_neutral'):
        print('\nRaw' if adjustment == 'raw' else '\nAfter removing market exposure')
        print(f"{'pair':<28}{'yrs':>4}{'narrow':>8}{'middle':>8}{'wide':>8}{'nar-wide':>9}{'t_NW':>7}"
              f"{'t<1976':>8}{'t>=1976':>8}{'indep':>7}  from")
        for r in result['prediction']:
            if r['adjustment'] != adjustment:
                continue
            split = (f"{r['t_before_1976']:8.2f}{r['t_since_1976']:8.2f}" if 't_before_1976' in r else f"{'':>16}")
            print(f"{r['label']:<28}{r['horizon_years']:>4}{r['cheap']:8.2f}{r['middle']:8.2f}{r['expensive']:8.2f}"
                  f"{r['cheap_minus_expensive']:+9.2f}{r['t_nw']:7.2f}{split}{r['n_independent']:7.1f}  {r['first_month']}")

    print(f"\n2. Rotation: {result['core']:.0%}-{result['max']:.0%} in tech or growth, rest 50/50 value and high "
          f"dividend. Real returns, monthly rebalancing.")
    print(f"   Tech {result['periods']['tech']}; growth {result['periods']['growth']}.")
    print(f"{'strategy':<48}{'real ret':>9}{'vol':>7}{'Sharpe':>8}{'max DD':>8}{'avg wt':>8}{'turn/yr':>8}"
          f"{'vs fixed':>9}{'t_NW':>7}{'boot p':>8}{'1st':>7}{'2nd':>7}")
    for s in result['rotation']:
        vs = (f"{s['excess_return']:+9.2f}{(s['t_nw'] or float('nan')):7.2f}{s['bootstrap_p']:8.3f}"
              f"{s['excess_first_half']:+7.2f}{s['excess_second_half']:+7.2f}  {s['halves']}") if 'excess_return' in s else ''
        print(f"{s['label']:<48}{s['annual_real_return']:9.2f}{s['volatility']:7.2f}{s['sharpe']:8.2f}"
              f"{s['max_drawdown']:8.1f}{s['average_weight']:8.1f}{s['turnover_per_year']:8.1f}{vs}")
    print('\nShare each rule sets now:')
    for c in result['current']:
        print(f"  {c['asset']:<7}{c['rule']:<8}{c['as_of']}: {c['weight']:.0f}%")

    if args.out:
        os.makedirs(args.out, exist_ok=True)
        meta = [{'label': 'value_spread.py', 'value': open(__file__, encoding='utf-8').read(), 'type': 'code',
                 'lang': 'python'},
                {'label': 'Input', 'value': 'Kenneth French BE/ME, industry and dividend-yield portfolios; Shiller CPI'}]
        for name in ('prediction', 'rotation', 'current', 'spread'):
            with open(os.path.join(args.out, f'spread_{name}.json'), 'w') as f:
                json.dump({'rows': _clean(result[name]), 'meta': meta}, f, allow_nan=False)
    return result


if __name__ == '__main__':
    main()
