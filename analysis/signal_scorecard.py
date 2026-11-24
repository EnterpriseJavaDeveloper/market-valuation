"""Signal scorecard: does a valuation signal predict future real stock returns?

Each signal is regressed against the annualized real total return of the
S&P 500 (dividends reinvested) over the following 1, 5 and 10 years, using
Shiller's monthly data, and scored on:

- in-sample slope with Newey-West (HAC) standard errors, since monthly
  observations of multi-year returns overlap heavily and ordinary t-stats
  are inflated several-fold;
- the median t-stat of non-overlapping regressions (one observation per
  horizon), across every possible starting month - a check that does not
  depend on the overlap correction;
- t-stats before and after 1960 (is the relationship stable?);
- out-of-sample R^2 against the historical mean (Campbell & Thompson
  2008): at each month the signal's regression is refit on returns already
  known, then used to forecast; Clark & West (2007) test of whether it beats
  the mean;
- for each signal, whether it mean-reverts (ADF test) and its half-life.

A signal passes only if it has the expected sign, |t| >= 3 in-sample (Harvey,
Liu & Zhu 2016), a positive out-of-sample R^2, and a Clark-West p-value below
0.05 divided by the number of tests (Bonferroni).

Signals are built only from data known at the time: earnings and dividends
are lagged EARNINGS_LAG months (they are reported after the quarter), and
the fair-value models are refit each month on data up to that month. The
app's fair-value gap as displayed (fit on all of history) is also reported,
in-sample only, because it uses future data.

Run:  python -m analysis.signal_scorecard --shiller shiller.xls --out <dir>
"""
import argparse
import json
import math
import os
import sys
from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd
import statsmodels.api as sm
from scipy import stats
from statsmodels.tsa.stattools import adfuller

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from app.services.valuation_models import MODELS  # noqa: E402  (same models the app uses)

HORIZONS = (12, 60, 120)          # months
EARNINGS_LAG = 3                  # months between a quarter's end and its earnings being known
SAMPLE_START = pd.Period('1910-01', 'M')   # common start for every signal
MODEL_FIT_START = pd.Period('1900-01', 'M')  # the app fits its models from 1900
MIN_MODEL_HISTORY = 120           # months of data before a real-time model fit is used
OOS_START = pd.Period('1930-01', 'M')      # first out-of-sample forecast
SPLIT = pd.Period('1960-01', 'M')
PASS_T = 3.0

# Shiller "Data" sheet column positions (row 8 is the header).
_COLUMNS = {0: 'date', 4: 'cpi', 6: 'gs10', 7: 'real_price', 8: 'real_dividend',
            9: 'real_tr_price', 10: 'real_earnings'}


@dataclass(frozen=True)
class Signal:
    key: str
    label: str
    expected_sign: int   # -1: high value -> low future returns
    real_time: bool      # False: uses data from after the month it is dated
    note: str


SIGNALS = [
    Signal('linear_gap', 'Linear fair-value gap', -1, True,
           "log(price / fair value), linear model refit each month on data known then"),
    Signal('log_gap', 'Log fair-value gap', -1, True,
           "log(price / fair value), log model refit each month on data known then"),
    Signal('cape', 'CAPE (log)', -1, True,
           "log(real price / 10-year average real earnings)"),
    Signal('ecy', 'Excess CAPE yield', +1, True,
           "1/CAPE minus the real 10-year yield (10-year yield less trailing 10-year inflation), %"),
    Signal('linear_gap_app', 'Linear gap as shown in app', -1, False,
           "linear model fit once on all data 1900-today, as the app displays it (uses future data)"),
    Signal('log_gap_app', 'Log gap as shown in app', -1, False,
           "log model fit once on all data 1900-today, as the app displays it (uses future data)"),
]


# ---------------------------------------------------------------- data

def load_shiller(path):
    raw = pd.read_excel(path, sheet_name='Data', skiprows=range(0, 7), skipfooter=1, header=0)
    df = raw.iloc[:, list(_COLUMNS)].copy()
    df.columns = list(_COLUMNS.values())
    df['month'] = [_month(v) for v in df['date']]
    df = df.dropna(subset=['month']).drop(columns='date').set_index('month')
    return df.apply(pd.to_numeric, errors='coerce').sort_index()


def _month(value):
    """Shiller dates are year.month floats (October is 2026.1)."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(v):
        return None
    year = int(v)
    month = round((v - year) * 100)
    return pd.Period(year=year, month=month, freq='M') if 1 <= month <= 12 else None


def forward_returns(df, horizon):
    """Annualized log real total return from each month over the next `horizon` months."""
    log_tr = np.log(df['real_tr_price'])
    return (log_tr.shift(-horizon) - log_tr) * 12 / horizon


# ---------------------------------------------------------------- signals

def cape(df, lag=EARNINGS_LAG):
    earnings_10y = df['real_earnings'].shift(lag).rolling(120, min_periods=120).mean()
    return df['real_price'] / earnings_10y


def build_signals(df, lag=EARNINGS_LAG):
    c = cape(df, lag)
    inflation_10y = (df['cpi'] / df['cpi'].shift(120)) ** (1 / 10) - 1
    real_yield = df['gs10'] / 100 - inflation_10y
    signals = {
        'cape': np.log(c),
        'ecy': (1 / c - real_yield) * 100,
        'linear_gap': model_gap_real_time(df, MODELS['linear'], lag),
        'log_gap': model_gap_real_time(df, MODELS['log'], lag),
        'linear_gap_app': model_gap_full_sample(df, MODELS['linear']),
        'log_gap_app': model_gap_full_sample(df, MODELS['log']),
    }
    return pd.DataFrame(signals)


def _model_frame(df, lag):
    frame = pd.DataFrame({'Dividend': df['real_dividend'].shift(lag),
                          'Earnings': df['real_earnings'].shift(lag),
                          'Rate GS10': df['gs10'], 'Price': df['real_price']})
    return frame[frame.index >= MODEL_FIT_START].dropna()


def model_gap_real_time(df, model, lag=EARNINGS_LAG):
    """log(price / fair value) where each month's fair value comes from a fit
    on data up to that month only. Non-positive fair values give NaN."""
    frame = _model_frame(df, lag)
    gaps = pd.Series(np.nan, index=df.index)
    for i in range(MIN_MODEL_HISTORY, len(frame)):
        train = frame.iloc[:i + 1]
        coefficients = model.fit(train)
        row = frame.iloc[i]
        fair = model.price(coefficients, row['Dividend'], row['Earnings'], row['Rate GS10'])
        if fair > 0:
            gaps[frame.index[i]] = math.log(row['Price'] / fair)
    return gaps


def model_gap_full_sample(df, model):
    """The gap the app shows: one fit on all data from 1900 (unlagged, as the app does)."""
    frame = _model_frame(df, lag=0)
    coefficients = model.fit(frame)
    fair = model.price(coefficients, frame['Dividend'], frame['Earnings'], frame['Rate GS10'])
    gap = pd.Series(np.where(fair > 0, np.log(frame['Price'] / np.where(fair > 0, fair, 1)), np.nan),
                    index=frame.index)
    return gap.reindex(df.index)


# ---------------------------------------------------------------- statistics

def hac_ols(y, x, lags):
    """OLS of y on [1, x] with Newey-West standard errors."""
    X = sm.add_constant(np.asarray(x, dtype=float))
    return sm.OLS(np.asarray(y, dtype=float), X).fit(cov_type='HAC', cov_kwds={'maxlags': lags})


def non_overlapping_t(y, x, horizon):
    """Median t-stat of the slope across regressions on every `horizon`-th month (ordinary SEs)."""
    ts = []
    for offset in range(horizon):
        ys, xs = y[offset::horizon], x[offset::horizon]
        if len(ys) >= 6:
            ts.append(sm.OLS(ys, sm.add_constant(xs)).fit().tvalues[1])
    return float(np.median(ts)) if ts else None


def out_of_sample(signal, target, horizon, start=OOS_START):
    """Expanding-window forecasts from `start`; a regression at month t uses only
    pairs whose returns were complete by t. Returns a DataFrame of forecasts."""
    data = pd.DataFrame({'s': signal, 'r': target}).dropna(subset=['s'])
    rows = []
    for t in data.index[data.index >= start]:
        known = data[(data.index <= t - horizon)].dropna()
        actual = data.at[t, 'r']
        if len(known) < 60 or pd.isna(actual):
            continue
        slope, intercept = np.polyfit(known['s'], known['r'], 1)
        rows.append({'month': t, 'actual': actual, 'model': intercept + slope * data.at[t, 's'],
                     'mean': known['r'].mean()})
    return pd.DataFrame(rows).set_index('month') if rows else pd.DataFrame()


def oos_r2(forecasts):
    e_model = forecasts['actual'] - forecasts['model']
    e_mean = forecasts['actual'] - forecasts['mean']
    return 1 - (e_model ** 2).sum() / (e_mean ** 2).sum()


def clark_west_p(forecasts, horizon):
    """One-sided p-value that the model forecasts beat the historical mean (Clark & West 2007)."""
    e_mean = forecasts['actual'] - forecasts['mean']
    e_model = forecasts['actual'] - forecasts['model']
    f = e_mean ** 2 - (e_model ** 2 - (forecasts['mean'] - forecasts['model']) ** 2)
    fit = sm.OLS(f.values, np.ones(len(f))).fit(cov_type='HAC', cov_kwds={'maxlags': horizon})
    return float(1 - stats.norm.cdf(fit.tvalues[0]))


def mean_reversion(signal):
    """ADF p-value and AR(1) half-life (years) of a signal."""
    s = signal.dropna()
    adf_p = float(adfuller(s.values, autolag='AIC', result_object=False)[1])
    phi = sm.OLS(s.values[1:], sm.add_constant(s.values[:-1])).fit().params[1]
    half_life = math.log(0.5) / math.log(phi) / 12 if 0 < phi < 1 else None
    return adf_p, half_life


# ---------------------------------------------------------------- scorecard

def score(df, signals):
    real_time = [s for s in SIGNALS if s.real_time]
    alpha = 0.05 / (len(real_time) * len(HORIZONS))
    rows, cumulative = [], []
    for spec in SIGNALS:
        signal = signals[spec.key]
        signal = signal[signal.index >= SAMPLE_START]
        for horizon in HORIZONS:
            target = forward_returns(df, horizon)
            pairs = pd.DataFrame({'s': signal, 'r': target}).dropna()
            fit = hac_ols(pairs['r'], pairs['s'], horizon)
            early, late = pairs[pairs.index < SPLIT], pairs[pairs.index >= SPLIT]
            row = {
                'signal': spec.key, 'label': spec.label, 'real_time': spec.real_time,
                'horizon_years': horizon // 12, 'expected_sign': spec.expected_sign,
                'slope': float(fit.params[1]), 't_nw': float(fit.tvalues[1]),
                't_non_overlapping': non_overlapping_t(pairs['r'].values, pairs['s'].values, horizon),
                't_before_1960': float(hac_ols(early['r'], early['s'], horizon).tvalues[1]),
                't_since_1960': float(hac_ols(late['r'], late['s'], horizon).tvalues[1]),
                'r2_in_sample': float(fit.rsquared), 'n_months': int(len(pairs)),
                'n_independent': round(len(pairs) / horizon, 1),
                'first_month': str(pairs.index[0]), 'last_month': str(pairs.index[-1]),
                'oos_r2': None, 'clark_west_p': None, 'alpha': alpha, 'passes': False,
            }
            row['sign_ok'] = bool(np.sign(row['slope']) == spec.expected_sign)
            if spec.real_time:
                forecasts = out_of_sample(signal, target, horizon)
                row['oos_r2'] = float(oos_r2(forecasts))
                row['clark_west_p'] = clark_west_p(forecasts, horizon)
                row['passes'] = bool(row['sign_ok'] and abs(row['t_nw']) >= PASS_T
                                     and row['oos_r2'] > 0 and row['clark_west_p'] < alpha)
                if horizon == HORIZONS[-1]:
                    e_mean = forecasts['actual'] - forecasts['mean']
                    e_model = forecasts['actual'] - forecasts['model']
                    gain = (e_mean ** 2 - e_model ** 2).cumsum()
                    cumulative += [{'month': str(m), 'signal': spec.key, 'cumulative_sse_gain': round(float(v), 5)}
                                   for m, v in gain.items()]
            rows.append(row)
    return rows, cumulative


def current_readings(df, signals):
    """Each signal's latest value, its implied 10-year real return and mean-reversion stats."""
    horizon = HORIZONS[-1]
    target = forward_returns(df, horizon)
    out = []
    for spec in SIGNALS:
        signal = signals[spec.key]
        signal = signal[signal.index >= SAMPLE_START]
        latest = signal.dropna()
        pairs = pd.DataFrame({'s': signal, 'r': target}).dropna()
        fit = hac_ols(pairs['r'], pairs['s'], horizon)
        x = np.array([1.0, latest.iloc[-1]])
        mean = float(x @ fit.params)
        se = float(math.sqrt(x @ fit.cov_params() @ x))
        adf_p, half_life = mean_reversion(latest)
        out.append({'signal': spec.key, 'label': spec.label, 'real_time': spec.real_time,
                    'as_of': str(latest.index[-1]), 'value': float(latest.iloc[-1]),
                    'percentile': float((latest <= latest.iloc[-1]).mean() * 100),
                    'expected_10y_real_return': mean * 100,
                    'ci_low': (mean - 1.96 * se) * 100, 'ci_high': (mean + 1.96 * se) * 100,
                    'adf_p': adf_p, 'half_life_years': half_life, 'note': spec.note})
    return out


def run(shiller_path):
    df = load_shiller(shiller_path)
    signals = build_signals(df)
    rows, cumulative = score(df, signals)
    return {'scorecard': rows, 'current': current_readings(df, signals), 'cumulative': cumulative,
            'data_through': str(df['real_tr_price'].dropna().index[-1])}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--shiller', required=True, help='path to Shiller ie_data.xls')
    parser.add_argument('--out', help='directory for scorecard JSON files')
    args = parser.parse_args(argv)
    result = run(args.shiller)

    print(f"Data through {result['data_through']}. Pass: expected sign, |t_NW| >= {PASS_T}, "
          f"OOS R2 > 0, Clark-West p < {result['scorecard'][0]['alpha']:.4f}\n")
    print(f"{'signal':<28}{'yrs':>4}{'slope':>8}{'t_NW':>7}{'t_nonov':>8}{'t<1960':>8}{'t>=1960':>8}"
          f"{'R2':>6}{'OOS R2':>8}{'CW p':>8}  pass")
    for r in result['scorecard']:
        oos = '' if r['oos_r2'] is None else f"{r['oos_r2']:8.3f}{r['clark_west_p']:8.4f}"
        print(f"{r['label']:<28}{r['horizon_years']:>4}{r['slope']:8.3f}{r['t_nw']:7.2f}"
              f"{(r['t_non_overlapping'] or float('nan')):8.2f}{r['t_before_1960']:8.2f}{r['t_since_1960']:8.2f}"
              f"{r['r2_in_sample']:6.2f}{oos or ' (uses future data)':>16}  {'YES' if r['passes'] else ''}")
    print("\nCurrent readings (10-year expected real return, 95% CI of the mean):")
    for c in result['current']:
        hl = f"{c['half_life_years']:.1f}y" if c['half_life_years'] else 'n/a'
        print(f"  {c['label']:<28} {c['as_of']}  value {c['value']:7.3f} ({c['percentile']:.0f}th pct)  "
              f"{c['expected_10y_real_return']:5.1f}% [{c['ci_low']:5.1f}, {c['ci_high']:5.1f}]  "
              f"ADF p {c['adf_p']:.3f}  half-life {hl}")

    if args.out:
        os.makedirs(args.out, exist_ok=True)
        code = open(__file__, encoding='utf-8').read()
        meta = [{'label': 'signal_scorecard.py', 'value': code, 'type': 'code', 'lang': 'python'},
                {'label': 'Input', 'value': f"Shiller ie_data.xls, data through {result['data_through']}"}]
        for name in ('scorecard', 'current', 'cumulative'):
            with open(os.path.join(args.out, f'{name}.json'), 'w') as f:
                json.dump({'rows': _clean(result[name]), 'meta': meta}, f, allow_nan=False)
    return result


def _clean(rows):
    """JSON-safe rows: NaN and inf become null."""
    def fix(v):
        return None if isinstance(v, float) and not math.isfinite(v) else v
    return [{k: fix(v) for k, v in r.items()} for r in rows]


if __name__ == '__main__':
    main()
