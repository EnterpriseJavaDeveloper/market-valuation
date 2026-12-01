import os
import time
from dataclasses import dataclass
from datetime import date

from dateutil.relativedelta import relativedelta
from urllib.parse import urljoin

import numpy as np
import pandas as pd
import pickle
import requests
from bs4 import BeautifulSoup

from flask import current_app
from sqlalchemy import and_, func
import logging

from app.shared.caching import cache
from app.shared.database import db
from app.models.Coefficients import Coefficients
from app.models.RegressionData import RegressionData
from app.services.valuation_models import MODELS, get_model

_HEADERS = {'User-Agent': 'Mozilla/5.0'}
_OLE2_SIGNATURE = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'


@dataclass(frozen=True)
class DividendData:
    dividend: float
    growth_pct: float
    as_of: date


class MonthNotFinal(ValueError):
    """Shiller's average for the month still covers only part of it."""


@dataclass(frozen=True)
class MonthMarketData:
    price: float
    treasury_yield: float


def _shiller_month(raw_date):
    """Shiller dates are year.month floats, so October is 2026.1 (not 2026.10).

    Returns the first of that month, or None for non-date cells.
    """
    try:
        value = float(raw_date)
    except (TypeError, ValueError):
        return None
    if pd.isna(value):
        return None
    year = int(value)
    month = round((value - year) * 100)
    if not 1 <= month <= 12:
        return None
    return date(year, month, 1)


class ShillerDataService:
    # Shiller's site links to the current ie_data.xls. Each upload gets a new
    # URL, so the link is looked up from this page on every refresh instead of
    # being hard-coded (a hard-coded link stopped updating in Sep 2024).
    shiller_page_url = "https://shillerdata.com/"
    file = "../shiller.xls"
    model_file = "../ml_model_regression.pkl"
    # Bump when the model file's layout changes; an older file is refit.
    model_file_version = 2
    shiller_df = pd.DataFrame()
    incomplete_data = pd.DataFrame()
    last_date = ''

    @classmethod
    @cache.cached(timeout=86400, key_prefix='shiller_data')
    def initialize_shiller_data(cls):
        """Every registered model, fitted, with its fair-value history.

        Returns {'models': {name: {'coefficients', 'historicaldata'}}, 'lastdate': 'YYYY/MM/01'}.
        """
        use_existing = cls.download_shiller_data()
        if use_existing:
            stored = cls._load_model_file()
            if stored is not None:
                print('Using existing model')
                return stored
            print('Stored model file is missing, outdated, or lacks a registered model; refitting')
            cls._parse_data_file()
        fitted = cls.fit_models()
        cls._save_coefficients(fitted['models'])
        return fitted

    @classmethod
    def coefficients(cls, model=None):
        return cls.initialize_shiller_data()['models'][get_model(model).name]['coefficients']

    @classmethod
    def history(cls, model=None):
        return cls.initialize_shiller_data()['models'][get_model(model).name]['historicaldata']

    @classmethod
    def fit_models(cls):
        """Fit every registered model on the parsed Shiller data and save the result."""
        df = cls.shiller_df
        models = {}
        for name, model in MODELS.items():
            coefficients = model.fit(df)
            history = df[['Date', 'Price']].copy()
            history['FairValue'] = model.price(coefficients, df['Dividend'], df['Earnings'], df['Rate GS10'])
            history = history.join(df[['Dividend', 'Earnings', 'P', 'D', 'E', 'Rate GS10']])
            history = history.rename(str.lower, axis='columns')
            history = history.rename(columns={'p': 'actualprice', 'd': 'actualdividend', 'e': 'actualearnings'})
            history['valuation'] = history['price'] / history['fairvalue']
            models[name] = {'coefficients': coefficients,
                            'historicaldata': RegressionData(history)['price_fairvalue']}

        fitted = {'models': models, 'lastdate': cls.last_date}
        with open(cls.model_file, 'wb') as f:
            pickle.dump({'version': cls.model_file_version, **fitted,
                         'missing': RegressionData(cls.incomplete_data)}, f)
        return fitted

    @classmethod
    def _load_model_file(cls):
        """The stored fit, or None if it is missing, older, or lacks a registered model."""
        try:
            with open(cls.model_file, 'rb') as f:
                stored = pickle.load(f)
        except (OSError, pickle.UnpicklingError, EOFError, AttributeError, ImportError):
            return None
        if not isinstance(stored, dict) or stored.get('version') != cls.model_file_version:
            return None
        if set(stored.get('models', {})) != set(MODELS):
            return None
        return {'models': stored['models'], 'lastdate': stored['lastdate']}

    @classmethod
    def _save_coefficients(cls, models):
        """Record each model's coefficients in the database, once per distinct fit."""
        with current_app.app_context():
            for name, fitted in models.items():
                c = fitted['coefficients']
                exists = db.session.query(func.count()).select_from(Coefficients).filter(and_(
                    Coefficients.model == name,
                    Coefficients.treasury == c.treasury,
                    Coefficients.dividend == c.dividend,
                    Coefficients.earnings == c.earnings,
                )).scalar()
                if not exists:
                    db.session.add(Coefficients(c.name, c.intercept, c.treasury, c.earnings, c.dividend,
                                                c.create_date, model=name))
            db.session.commit()

    @classmethod
    def download_shiller_data(cls):
        use_existing = False
        if not os.path.exists(cls.file):
            print('Retrieving new shiller data file')
            cls.fetch_data_file()
        else:
            modified = os.path.getmtime(cls.file)
            dayssince = (time.time() - modified) / 3600 / 24
            if dayssince > 10:
                print('Retrieving new shiller data file')
                try:
                    cls.fetch_data_file()
                except Exception:
                    # A stale model beats failing startup; retry next refresh.
                    logging.getLogger(__name__).exception(
                        'Refreshing Shiller data failed; using existing %s', cls.file)
            else:
                print('Use existing stored model')
                use_existing = True

        if not use_existing:
            cls._parse_data_file()
        return use_existing

    @classmethod
    def _parse_data_file(cls):
        df = pd.read_excel(cls.file, sheet_name='Data', skiprows=range(0, 7), skipfooter=1, usecols='A:D,G:I,K')
        df.replace({'D',''}, np.nan, inplace=True)
        df.replace({'Dividend',''}, np.nan, inplace=True)
        df.replace({'Earnings', ''}, np.nan, inplace=True)
        df.replace({'E', ''}, np.nan, inplace=True)
        cls.incomplete_data = df[df[['Dividend', 'Earnings', 'D', 'E']].isna().any(axis=1)]
        df.dropna(subset=['Dividend', 'Earnings', 'D', 'E'], inplace=True)
        df['Date'] = df['Date'].astype(str).replace(r'\.', '/', regex=True).apply(lambda x: x + '0' if len(x) == 6 else x).apply(lambda x: x + '/01')
        last_date = df['Date'].iloc[-1]
        print(last_date)
        # Fit from Jan 1900 onward.
        i = df.index[df['Date'] == '1900/01/01'].tolist()[0]
        cls.shiller_df = df.drop(df.index[:i])
        cls.last_date = last_date

    @classmethod
    def latest_dividend(cls, as_of=None):
        """Latest S&P 500 dividend in the Shiller data, at or before the month
        as_of if given, and its year-over-year growth."""
        if not os.path.exists(cls.file):
            cls.fetch_data_file()
        df = pd.read_excel(cls.file, sheet_name='Data', skiprows=range(0, 7), skipfooter=1, usecols='A:D')
        return cls.dividend_from_frame(df, as_of)

    @classmethod
    def dividend_from_frame(cls, df, as_of=None):
        """Latest monthly dividend (column D, annualized, nominal) and its growth
        over the same month a year earlier; only months at or before as_of count.

        Shiller fills D monthly by interpolating between quarterly reports, and
        leaves it blank for the most recent months, which are skipped.
        """
        dividends = pd.to_numeric(df['D'], errors='coerce')
        by_month = {}
        for raw_date, dividend in zip(df['Date'], dividends):
            month = _shiller_month(raw_date)
            if month is not None and pd.notna(dividend) and (as_of is None or month <= as_of):
                by_month[month] = float(dividend)
        if not by_month:
            raise ValueError(f"no dividend data in {cls.file}"
                             + (f" at or before {as_of:%Y-%m}" if as_of else ""))

        latest = max(by_month)
        year_ago = date(latest.year - 1, latest.month, 1)
        if year_ago not in by_month:
            raise ValueError(f"no dividend for {year_ago:%Y-%m} to compute growth against {latest:%Y-%m}")
        growth_pct = (by_month[latest] / by_month[year_ago] - 1) * 100
        return DividendData(dividend=by_month[latest], growth_pct=growth_pct, as_of=latest)

    @classmethod
    def month_market_data(cls, month, require_final=True):
        """Nominal S&P price and 10-year yield for a finished month (monthly averages).

        Shiller publishes these for recent months before that month's
        dividend and earnings are in, so they cover months after last_date.
        """
        df = pd.read_excel(cls.file, sheet_name='Data', skiprows=range(0, 7), skipfooter=1,
                           usecols='A:B,G')
        return cls.month_market_data_from_frame(df, month, require_final)

    @classmethod
    def month_market_data_from_frame(cls, df, month, require_final=True):
        """The month's price and yield, by default only once Shiller's average for it is final.

        Shiller's newest row is the average of the month so far, so a month
        counts as final only once the file also has a row for the month after.
        """
        rows = cls._market_rows(df)
        if month not in rows:
            raise ValueError(f"no Shiller price and 10-year yield for {month:%Y-%m} in {cls.file}")
        following = month + relativedelta(months=1)
        if require_final and following not in rows:
            raise MonthNotFinal(f"Shiller's {month:%Y-%m} average is not final yet "
                                f"(no {following:%Y-%m} row in {cls.file})")
        return rows[month]

    @classmethod
    def latest_treasury_yield(cls):
        """The newest 10-year Treasury yield (%) in the Shiller data and its month.

        The newest month may be an average of only part of the month; as a
        fallback for a live quote, that is still the most current figure.
        """
        if not os.path.exists(cls.file):
            cls.fetch_data_file()
        df = pd.read_excel(cls.file, sheet_name='Data', skiprows=range(0, 7), skipfooter=1, usecols='A:B,G')
        return cls.latest_treasury_yield_from_frame(df)

    @classmethod
    def latest_treasury_yield_from_frame(cls, df):
        rows = cls._market_rows(df)
        if not rows:
            raise ValueError(f"no 10-year yield in {cls.file}")
        month = max(rows)
        return rows[month].treasury_yield, month

    @staticmethod
    def _market_rows(df):
        """Each month's price and 10-year yield, for months that have both."""
        rows = {}
        for raw_date, price, rate in zip(df['Date'], pd.to_numeric(df['P'], errors='coerce'),
                                         pd.to_numeric(df['Rate GS10'], errors='coerce')):
            m = _shiller_month(raw_date)
            if m is not None and pd.notna(price) and pd.notna(rate):
                rows[m] = MonthMarketData(price=float(price), treasury_yield=float(rate))
        return rows

    @classmethod
    def fetch_data_file(cls, session=None):
        """Download the current ie_data.xls linked from Shiller's site to cls.file."""
        http = session or requests
        page = http.get(cls.shiller_page_url, headers=_HEADERS, timeout=30)
        page.raise_for_status()
        data_url = cls.find_data_url(page.text)

        response = http.get(data_url, headers=_HEADERS, timeout=120)
        response.raise_for_status()
        # Legacy .xls files are OLE2 compound documents.
        if not response.content.startswith(_OLE2_SIGNATURE):
            raise RuntimeError(f"{data_url} did not return an .xls file")

        # Write to a temp file and swap it in, so a failed download never
        # leaves a truncated shiller.xls behind.
        partial = cls.file + '.partial'
        with open(partial, 'wb') as f:
            f.write(response.content)
        os.replace(partial, cls.file)

    @classmethod
    def find_data_url(cls, html):
        """Return the absolute URL of the ie_data.xls link in Shiller's page."""
        for link in BeautifulSoup(html, 'html.parser').find_all('a', href=True):
            href = link['href']
            if 'ie_data.xls' in href:
                return urljoin(cls.shiller_page_url, href)
        raise RuntimeError(f"no ie_data.xls link found on {cls.shiller_page_url}")
