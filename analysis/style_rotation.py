"""Backtest of rotating between tech and value/dividend stocks by market valuation.

The plan being tested: stay fully invested; hold a fixed core in tech and add
a swing allocation to tech when the market's fair-value gap ranks cheap,
fading it back into value and high-dividend stocks as the gap ranks
expensive. Accounts are Roth (tax-free), so rotating costs no tax.

- tech: the HiTec industry portfolio; defensive: 50% value (highest 30%
  book-to-market) + 50% high dividend (highest 30% dividend yield), all
  Kenneth French value-weighted portfolios.
- tech weight = core + swing x (1 - percentile) for the smooth rule, or core
  + swing / core + swing/2 / core by thirds; the percentile is the gap's
  real-time rank against its history since 1920 (allocation_backtest).
- Benchmark: a fixed blend at the average tech weight (core + swing/2), so
  any edge must come from the timing. The total market is shown for context.
- From 1990 only, when tech became a large part of the market. 36 years
  hold only about 6 independent 5-year periods, so this describes what the
  rule would have done; it cannot establish significance on its own.

Real returns (deflated by Shiller's CPI), rebalanced monthly, before costs.

Run:  python -m analysis.style_rotation --shiller shiller.xls --cache <dir> [--core 0.3 --max 0.5] [--out <dir>]
"""
import argparse
import json
import os

import pandas as pd

from analysis.allocation_backtest import (RULES, compare, expanding_percentile, run_strategy, stats_for,
                                          stock_weight)
from analysis.signal_scorecard import _clean, load_shiller, model_gap_real_time
from analysis.style_premise import SIGNALS, TECH_START, load_groups

CORE, MAX_TECH = 0.30, 0.50
SPLIT = pd.Period('2008-01', 'M')


def real_returns(groups, cpi):
    """Monthly real returns of tech, the defensive blend, the market and T-bills."""
    inflation = (cpi / cpi.shift(1)).reindex(groups.index)
    nominal = pd.DataFrame({'tech': groups['tech'],
                            'defensive': (groups['value'] + groups['dividend']) / 2,
                            'market': groups['market'], 'rf': groups['rf']})
    return nominal.add(1).div(inflation, axis=0).sub(1)


def rule_label(rule, core, max_tech):
    if rule == 'smooth':
        return 'smooth'
    return f'thirds ({max_tech:.0%} / {(core + max_tech) / 2:.0%} / {core:.0%} tech)'


def run(shiller_path, cache_dir=None, core=CORE, max_tech=MAX_TECH, start=TECH_START):
    df = load_shiller(shiller_path)
    groups = load_groups(cache_dir)
    returns = real_returns(groups, df['cpi'])
    pair = pd.DataFrame({'stocks': returns['tech'], 'cash': returns['defensive']})  # run_strategy's two assets
    period = returns[(returns.index >= start)].dropna().index
    fixed_weight = (core + max_tech) / 2

    def strategy(weight):
        return run_strategy(weight.reindex(returns.index), pair).loc[period]

    fixed = strategy(pd.Series(fixed_weight, index=returns.index))
    market = pd.DataFrame({'return': returns['market'].loc[period], 'weight': 1.0, 'turnover': 0.0})
    rf = returns['rf']

    def split(result):
        cmp = compare(result, fixed)
        diff = (result['return'] - fixed['return']).dropna()
        early, late = diff[diff.index < SPLIT], diff[diff.index >= SPLIT]
        cmp['excess_return_1990_2007'] = float(early.mean() * 12) * 100
        cmp['excess_return_2008_on'] = float(late.mean() * 12) * 100
        for key in ('excess_return_before_1976', 'excess_return_since_1976', 't_before_1976', 't_since_1976'):
            cmp.pop(key, None)
        return cmp

    summary = [{'strategy': 'fixed_blend', 'label': f'Fixed {fixed_weight:.0%} tech (benchmark)', 'signal': None,
                **stats_for(fixed, rf, core)},
               {'strategy': 'market', 'label': 'Total market', 'signal': None, **stats_for(market, rf, core),
                **split(market)}]
    relative, current = [], []
    for key, (name, model) in SIGNALS.items():
        percentile = expanding_percentile(model_gap_real_time(df, model))
        for rule in RULES:
            weight = stock_weight(percentile, rule, core, max_tech)
            result = strategy(weight)
            strategy_key = f'{key}_{rule}'
            label = f'{name}, {rule_label(rule, core, max_tech)}'
            stats = stats_for(result, rf, core)
            stats['average_tech_weight'] = stats.pop('average_stock_weight')
            summary.append({'strategy': strategy_key, 'label': label, 'signal': key, **stats, **split(result)})
            ratio = (1 + result['return']).cumprod() / (1 + fixed['return']).cumprod()
            relative += [{'month': str(m), 'strategy': strategy_key, 'relative_wealth': round(float(v), 5)}
                         for m, v in ratio.items()]
            latest = weight.dropna()
            current.append({'strategy': strategy_key, 'label': label, 'as_of': str(latest.index[-1]),
                            'tech_weight': float(latest.iloc[-1]) * 100})
    summary[0]['average_tech_weight'] = summary[0].pop('average_stock_weight')
    summary[1].pop('average_stock_weight')
    return {'summary': summary, 'relative': relative, 'current': current,
            'period': f'{period[0]} to {period[-1]}', 'core': core, 'max_tech': max_tech, 'fixed': fixed_weight}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--shiller', required=True, help='path to Shiller ie_data.xls')
    parser.add_argument('--cache', help='directory to keep the downloaded French files in')
    parser.add_argument('--core', type=float, default=CORE, help=f'tech share always held (default {CORE})')
    parser.add_argument('--max', type=float, default=MAX_TECH, help=f'tech share when the market is cheapest (default {MAX_TECH})')
    parser.add_argument('--out', help='directory for result JSON files')
    args = parser.parse_args(argv)
    if not 0 <= args.core < args.max <= 1:
        parser.error('need 0 <= --core < --max <= 1')
    result = run(args.shiller, args.cache, args.core, args.max)

    print(f"Period {result['period']}. Tech {result['core']:.0%}-{result['max_tech']:.0%}, rest 50/50 value and "
          f"high dividend; benchmark: fixed {result['fixed']:.0%} tech. Real returns, monthly rebalancing.\n")
    print(f"{'strategy':<52}{'real ret':>9}{'vol':>7}{'Sharpe':>8}{'max DD':>8}{'avg tech':>9}{'turn/yr':>8}"
          f"{'vs fixed':>9}{'t_NW':>7}{'boot p':>8}{'90-07':>7}{'08-26':>7}")
    for s in result['summary']:
        vs = (f"{s['excess_return']:+9.2f}{(s['t_nw'] or float('nan')):7.2f}{s['bootstrap_p']:8.3f}"
              f"{s['excess_return_1990_2007']:+7.2f}{s['excess_return_2008_on']:+7.2f}") if 'excess_return' in s else ''
        tech = s.get('average_tech_weight')
        print(f"{s['label']:<52}{s['annual_real_return']:9.2f}{s['volatility']:7.2f}{s['sharpe']:8.2f}"
              f"{s['max_drawdown']:8.1f}{(f'{tech:9.1f}' if tech is not None else f'{chr(32) * 6}n/a')}"
              f"{s['turnover_per_year']:8.1f}{vs}")
    print('\nTech share each rule sets now:')
    for c in result['current']:
        print(f"  {c['label']:<52} {c['as_of']}: {c['tech_weight']:.0f}% tech")

    if args.out:
        os.makedirs(args.out, exist_ok=True)
        meta = [{'label': 'style_rotation.py', 'value': open(__file__, encoding='utf-8').read(), 'type': 'code',
                 'lang': 'python'},
                {'label': 'Input', 'value': f"Kenneth French portfolios, Shiller CPI and gap; {result['period']}; "
                                            f"tech {result['core']:.0%}-{result['max_tech']:.0%}"}]
        for name in ('summary', 'relative', 'current'):
            with open(os.path.join(args.out, f'rotation_{name}.json'), 'w') as f:
                json.dump({'rows': _clean(result[name]), 'meta': meta}, f, allow_nan=False)
    return result


if __name__ == '__main__':
    main()
