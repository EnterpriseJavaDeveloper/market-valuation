"""Premise check for a style rotation: when the market looked cheap, did growth
and tech stocks go on to beat value and dividend stocks (and vice versa when
it looked expensive)?

Three questions:
1. Conditional returns: after the market's fair-value gap ranked cheap,
   middle or expensive (real-time percentile, as in allocation_backtest), how
   did growth do relative to value and dividend stocks over the next 1, 3 and
   5 years, and tech relative to both?
2. Market risk in disguise? The same, after removing each group's market
   exposure (beta). If growth's edge after "cheap" readings vanishes, the
   rotation is mostly a bet on the market, which the allocation backtest
   already found had no edge.
3. Bear markets: each decline of 20% or more since 1926, with every group's
   return from peak to trough and over the 2 years after the trough.

Groups (Kenneth French data library, value-weighted, monthly since 1926-27):
growth = lowest 30% book-to-market, value = highest 30% book-to-market,
dividend = highest 30% dividend yield, tech = the HiTec industry
(business equipment, software, telecom). Tech is studied only from 1990,
since before then it was a small part of the economy and the market.

Relative returns are log returns of one group minus another, annualized.
Significance uses Newey-West errors (overlapping returns); about N/h
independent periods underlie each estimate.

Run:  python -m analysis.style_premise --shiller shiller.xls --cache <dir> [--out <dir>]
"""
import argparse
import io
import json
import os
import zipfile

import numpy as np
import pandas as pd
import requests

from analysis.allocation_backtest import expanding_percentile
from analysis.signal_scorecard import MODELS, _clean, hac_ols, load_shiller, model_gap_real_time

FRENCH_BASE = 'https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/'
HORIZONS = (12, 36, 60)
SPLIT = pd.Period('1976-01', 'M')
TECH_START = pd.Period('1990-01', 'M')
BEAR_THRESHOLD = -0.20
RECOVERY_MONTHS = 24

# (group, file, column): value-weighted monthly returns.
GROUPS = {
    'growth': ('Portfolios_Formed_on_BE-ME_CSV.zip', 'Lo 30'),
    'value': ('Portfolios_Formed_on_BE-ME_CSV.zip', 'Hi 30'),
    'dividend': ('Portfolios_Formed_on_D-P_CSV.zip', 'Hi 30'),
    'tech': ('5_Industry_Portfolios_CSV.zip', 'HiTec'),
}
LABELS = {'growth': 'Growth', 'value': 'Value', 'dividend': 'High dividend', 'tech': 'Tech', 'market': 'Market'}
# (long, short, first month): "long minus short" relative returns.
PAIRS = [('growth', 'value', None), ('growth', 'dividend', None),
         ('tech', 'value', TECH_START), ('tech', 'dividend', TECH_START)]
SIGNALS = {'log_gap': ('Log fair-value gap', MODELS['log']), 'linear_gap': ('Linear fair-value gap', MODELS['linear'])}


# ---------------------------------------------------------------- data

def french_zip(name, cache_dir=None):
    path = os.path.join(cache_dir, name) if cache_dir else None
    if path and os.path.exists(path):
        return open(path, 'rb').read()
    response = requests.get(FRENCH_BASE + name, headers={'User-Agent': 'Mozilla/5.0'}, timeout=120)
    response.raise_for_status()
    if path:
        os.makedirs(cache_dir, exist_ok=True)
        with open(path, 'wb') as f:
            f.write(response.content)
    return response.content


def parse_french_monthly(text):
    """The file's first table (value-weighted monthly returns) as decimals, indexed by month."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(','))
    columns = [c.strip() for c in lines[start].split(',')[1:]]
    rows = {}
    for line in lines[start + 1:]:
        cells = [c.strip() for c in line.split(',')]
        if not (len(cells[0]) == 6 and cells[0].isdigit()):
            break  # end of the monthly table
        values = [float(c) for c in cells[1:len(columns) + 1]]
        rows[pd.Period(f'{cells[0][:4]}-{cells[0][4:]}', 'M')] = values
    df = pd.DataFrame.from_dict(rows, orient='index', columns=columns) / 100
    return df.mask(df <= -0.99)  # -99.99 / -999 mean missing


def load_groups(cache_dir=None):
    texts = {}
    out = {}
    for group, (name, column) in GROUPS.items():
        if name not in texts:
            with zipfile.ZipFile(io.BytesIO(french_zip(name, cache_dir))) as z:
                texts[name] = parse_french_monthly(z.read(z.namelist()[0]).decode('latin-1'))
        out[group] = texts[name][column]
    with zipfile.ZipFile(io.BytesIO(french_zip('F-F_Research_Data_Factors_CSV.zip', cache_dir))) as z:
        factors = parse_french_monthly(z.read(z.namelist()[0]).decode('latin-1'))
    out['market'] = factors['Mkt-RF'] + factors['RF']
    out['rf'] = factors['RF']
    return pd.DataFrame(out).sort_index()


# ---------------------------------------------------------------- analysis

def forward_log_return(returns, horizon):
    """Log return over the `horizon` months after each month (t+1 .. t+h)."""
    log = np.log1p(returns)
    return log[::-1].rolling(horizon, min_periods=horizon).sum()[::-1].shift(-1)


def beta_neutral(groups, long, short, sample):
    """Monthly long-minus-short return with its market exposure removed (full-sample beta)."""
    data = groups.loc[sample, [long, short, 'market', 'rf']].dropna()
    spread = data[long] - data[short]
    market_excess = data['market'] - data['rf']
    fit = hac_ols(spread, market_excess, 12)
    return spread - fit.params[1] * market_excess, float(fit.params[1])


def bucket(percentile):
    return pd.cut(percentile, [-0.001, 1 / 3, 2 / 3, 1.0], labels=['cheap', 'middle', 'expensive'])


def conditional_rows(groups, signals):
    rows = []
    for long, short, first in PAIRS:
        sample = groups.index[groups[[long, short]].notna().all(axis=1)]
        if first is not None:
            sample = sample[sample >= first]
        raw = (groups[long] - groups[short]).loc[sample]
        neutral, beta_gap = beta_neutral(groups, long, short, sample)
        for signal_key, percentile in signals.items():
            for horizon in HORIZONS:
                for adjusted, monthly in (('raw', raw), ('beta_neutral', neutral)):
                    fwd = forward_log_return(monthly, horizon) * 12 / horizon * 100  # annualized %
                    pairs = pd.DataFrame({'p': percentile, 'r': fwd}).dropna()
                    fit = hac_ols(pairs['r'], pairs['p'], horizon)
                    means = pairs.groupby(bucket(pairs['p']), observed=False)['r'].mean()
                    row = {'pair': f'{long}_vs_{short}', 'long': long, 'short': short,
                           'label': f'{LABELS[long]} vs {LABELS[short].lower()}',
                           'signal': signal_key, 'horizon_years': horizon // 12, 'adjustment': adjusted,
                           'cheap': float(means['cheap']), 'middle': float(means['middle']),
                           'expensive': float(means['expensive']),
                           'cheap_minus_expensive': float(means['cheap'] - means['expensive']),
                           'slope': float(fit.params[1]), 't_nw': float(fit.tvalues[1]),
                           'n_months': int(len(pairs)), 'n_independent': round(len(pairs) / horizon, 1),
                           'first_month': str(pairs.index[0]), 'beta_difference': beta_gap}
                    if first is None:
                        for label, part in (('before_1976', pairs[pairs.index < SPLIT]),
                                            ('since_1976', pairs[pairs.index >= SPLIT])):
                            row[f't_{label}'] = float(hac_ols(part['r'], part['p'], horizon).tvalues[1])
                    rows.append(row)
    return rows


def bear_markets(groups, threshold=BEAR_THRESHOLD, recovery=RECOVERY_MONTHS):
    """Each market decline of at least `threshold`, peak to trough, with every group's
    return over the decline and the `recovery` months after the trough."""
    wealth = (1 + groups['market'].dropna()).cumprod()
    episodes = []
    peak_month, peak_value = wealth.index[0], wealth.iloc[0]
    trough_month, trough_value = None, None
    for month, value in wealth.items():
        if value >= peak_value:
            # Back at a high: the decline since the last peak was a bear market if deep enough.
            if trough_value is not None and trough_value / peak_value - 1 <= threshold:
                episodes.append((peak_month, trough_month))
            peak_month, peak_value = month, value
            trough_month, trough_value = None, None
        elif trough_value is None or value < trough_value:
            trough_month, trough_value = month, value
    if trough_value is not None and trough_value / peak_value - 1 <= threshold:
        episodes.append((peak_month, trough_month))  # not yet recovered

    def total(group, start, end):
        r = groups.loc[(groups.index > start) & (groups.index <= end), group]
        if group == 'tech' and start < TECH_START:
            return None
        if r.isna().any() or len(r) == 0:
            return None
        return float(np.expm1(np.log1p(r).sum())) * 100

    rows = []
    for peak, trough in episodes:
        after = trough + recovery
        row = {'peak': str(peak), 'trough': str(trough), 'months_down': (trough - peak).n}
        for group in ('market', 'growth', 'value', 'dividend', 'tech'):
            row[f'{group}_decline'] = total(group, peak, trough)
            row[f'{group}_recovery'] = total(group, trough, after) if after <= groups.index[-1] else None
        rows.append(row)
    return rows


def betas(groups):
    rows = []
    for group in ('growth', 'value', 'dividend', 'tech'):
        for label, start in (('since_1926', None), ('since_1990', TECH_START)):
            data = groups[[group, 'market', 'rf']].dropna()
            if start is not None:
                data = data[data.index >= start]
            elif group == 'tech':
                continue
            fit = hac_ols(data[group] - data['rf'], data['market'] - data['rf'], 12)
            rows.append({'group': group, 'label': LABELS[group], 'period': label, 'beta': float(fit.params[1])})
    return rows


def run(shiller_path, cache_dir=None):
    groups = load_groups(cache_dir)
    df = load_shiller(shiller_path)
    signals = {key: expanding_percentile(model_gap_real_time(df, model)) for key, (_, model) in SIGNALS.items()}
    return {'conditional': conditional_rows(groups, signals), 'bear_markets': bear_markets(groups),
            'betas': betas(groups), 'data_through': str(groups['market'].dropna().index[-1])}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--shiller', required=True, help='path to Shiller ie_data.xls')
    parser.add_argument('--cache', help='directory to keep the downloaded French files in')
    parser.add_argument('--out', help='directory for result JSON files')
    args = parser.parse_args(argv)
    result = run(args.shiller, args.cache)

    print(f"Data through {result['data_through']}. Annualized relative log return (%), by the market's "
          f"real-time valuation percentile when the period began.\n")
    for adjustment in ('raw', 'beta_neutral'):
        print('Raw relative returns' if adjustment == 'raw' else
              '\nAfter removing market exposure (beta-neutral)')
        print(f"{'pair':<28}{'signal':<12}{'yrs':>4}{'cheap':>8}{'middle':>8}{'expens.':>8}{'chp-exp':>9}"
              f"{'t_NW':>7}{'t<1976':>8}{'t>=1976':>8}{'indep':>7}  from")
        for r in result['conditional']:
            if r['adjustment'] != adjustment:
                continue
            split = (f"{r['t_before_1976']:8.2f}{r['t_since_1976']:8.2f}" if 't_before_1976' in r else f"{'':>16}")
            print(f"{r['label']:<28}{r['signal']:<12}{r['horizon_years']:>4}{r['cheap']:8.2f}{r['middle']:8.2f}"
                  f"{r['expensive']:8.2f}{r['cheap_minus_expensive']:+9.2f}{r['t_nw']:7.2f}{split}"
                  f"{r['n_independent']:7.1f}  {r['first_month']}")

    print(f"\nBear markets (market down {abs(BEAR_THRESHOLD):.0%}+), % return peak to trough | next {RECOVERY_MONTHS} months:")
    print(f"{'peak':<9}{'trough':<9}{'mo':>4}  " + ''.join(f"{LABELS[g]:>22}" for g in ('market', 'growth', 'value', 'dividend', 'tech')))
    fmt = lambda v: '   n/a' if v is None else f'{v:6.0f}'
    for e in result['bear_markets']:
        cells = ''.join(f"{fmt(e[f'{g}_decline'])} |{fmt(e[f'{g}_recovery'])}        "
                        for g in ('market', 'growth', 'value', 'dividend', 'tech'))
        print(f"{e['peak']:<9}{e['trough']:<9}{e['months_down']:>4}  {cells}")

    print('\nMarket beta:')
    for b in result['betas']:
        print(f"  {b['label']:<14} {b['period']:<11} {b['beta']:.2f}")

    if args.out:
        os.makedirs(args.out, exist_ok=True)
        meta = [{'label': 'style_premise.py', 'value': open(__file__, encoding='utf-8').read(), 'type': 'code',
                 'lang': 'python'},
                {'label': 'Input', 'value': f"Kenneth French portfolios and Shiller ie_data.xls, through {result['data_through']}"}]
        for name in ('conditional', 'bear_markets', 'betas'):
            with open(os.path.join(args.out, f'style_{name}.json'), 'w') as f:
                json.dump({'rows': _clean(result[name]), 'meta': meta}, f, allow_nan=False)
    return result


if __name__ == '__main__':
    main()
