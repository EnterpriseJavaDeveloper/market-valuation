import os
import time
from dataclasses import dataclass
from datetime import date, datetime
from urllib.parse import urljoin

import numpy as np
import pandas as pd
import pickle
import requests
from bs4 import BeautifulSoup

from flask import current_app
from sklearn.linear_model import LinearRegression
from sklearn.model_selection import train_test_split
from sklearn import metrics
from sqlalchemy import and_, func
import logging

from app.shared.caching import cache
from app.shared.database import db
from app.models.Coefficients import Coefficients
from app.models.RegressionData import RegressionData

_HEADERS = {'User-Agent': 'Mozilla/5.0'}
_OLE2_SIGNATURE = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'


@dataclass(frozen=True)
class DividendData:
    dividend: float
    growth_pct: float
    as_of: date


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
    shiller_df = pd.DataFrame()
    incomplete_data = pd.DataFrame()
    last_date = ''

    @classmethod
    @cache.cached(timeout=86400, key_prefix='shiller_data')
    def initialize_shiller_data(cls):
        use_existing = cls.download_shiller_data()

        if not use_existing:
            regression_data = cls.get_ml_regression_data()
            # regression_data = cls.get_fitted_regression_data()

            treasury = float(regression_data['coefficients'].treasury)
            dividend = float(regression_data['coefficients'].dividend)
            earnings = float(regression_data['coefficients'].earnings)
            intercept = float(regression_data['coefficients'].intercept)

            with current_app.app_context():
                logger = logging.getLogger(__name__)

                query = db.session.query(Coefficients)
                query = query.filter(
                    and_(
                        Coefficients.treasury == treasury,
                        Coefficients.dividend == dividend,
                        Coefficients.earnings ==earnings
                    )
                )
                query = query.with_entities(func.count())
                query_str = str(query)
                logger.info(f"Executing query: {query_str}")
                coefficient_count = query.scalar()
                if coefficient_count == 0:
                    regression_values = Coefficients("S&P 500", intercept,
                                                     treasury,
                                                     earnings,
                                                     dividend,
                                                     regression_data['coefficients'].create_date)
                    db.session.add(regression_values)
                    db.session.commit()
        else:
            print('Using existing model')
            file = open('../ml_model_regression.pkl', 'rb')
            coefficient_data = pickle.load(file)
            historical_data = pickle.load(file)
            last_date = pickle.load(file)
            print (last_date)
            return {'coefficients': coefficient_data, 'historicaldata': historical_data, 'lastdate': last_date}
        return regression_data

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
            # drop all rows before Jan 1, 1960
            # i = 1068
            i = df.index[df['Date'] == '1900/01/01'].tolist()[0]
            # i = 4
            cls.shiller_df = df.drop(df.index[:i])
            cls.last_date = last_date
        return use_existing

    @classmethod
    def latest_dividend(cls):
        """Latest S&P 500 dividend in the Shiller data and its year-over-year growth."""
        if not os.path.exists(cls.file):
            cls.fetch_data_file()
        df = pd.read_excel(cls.file, sheet_name='Data', skiprows=range(0, 7), skipfooter=1, usecols='A:D')
        return cls.dividend_from_frame(df)

    @classmethod
    def dividend_from_frame(cls, df):
        """Latest monthly dividend (column D, annualized, nominal) and its growth
        over the same month a year earlier.

        Shiller fills D monthly by interpolating between quarterly reports, and
        leaves it blank for the most recent months, which are skipped.
        """
        dividends = pd.to_numeric(df['D'], errors='coerce')
        by_month = {}
        for raw_date, dividend in zip(df['Date'], dividends):
            month = _shiller_month(raw_date)
            if month is not None and pd.notna(dividend):
                by_month[month] = float(dividend)
        if not by_month:
            raise ValueError(f"no dividend data in {cls.file}")

        latest = max(by_month)
        year_ago = date(latest.year - 1, latest.month, 1)
        if year_ago not in by_month:
            raise ValueError(f"no dividend for {year_ago:%Y-%m} to compute growth against {latest:%Y-%m}")
        growth_pct = (by_month[latest] / by_month[year_ago] - 1) * 100
        return DividendData(dividend=by_month[latest], growth_pct=growth_pct, as_of=latest)

    @classmethod
    def month_market_data(cls, month):
        """Nominal S&P price and 10-year yield for a month (monthly averages).

        Shiller publishes these for recent months before that month's
        dividend and earnings are in, so they cover months after last_date.
        """
        df = pd.read_excel(cls.file, sheet_name='Data', skiprows=range(0, 7), skipfooter=1,
                           usecols='A:B,G')
        return cls.month_market_data_from_frame(df, month)

    @classmethod
    def month_market_data_from_frame(cls, df, month):
        for raw_date, price, rate in zip(df['Date'], pd.to_numeric(df['P'], errors='coerce'),
                                         pd.to_numeric(df['Rate GS10'], errors='coerce')):
            if _shiller_month(raw_date) == month:
                if pd.isna(price) or pd.isna(rate):
                    break
                return MonthMarketData(price=float(price), treasury_yield=float(rate))
        raise ValueError(f"no Shiller price and 10-year yield for {month:%Y-%m} in {cls.file}")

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

    @classmethod
    def get_fitted_regression_data(cls):
        mlr = LinearRegression()
        mlr.fit(cls.shiller_df[['Dividend', 'Earnings', 'Rate GS10']], cls.shiller_df['Price'])
        cls.shiller_df['FairValue'] = cls.shiller_df.loc[:, 'Dividend'] * mlr.coef_[0] + \
            cls.shiller_df.loc[:, 'Earnings'] * mlr.coef_[1] + cls.shiller_df.loc[:, 'Rate GS10'] * mlr.coef_[2] + \
            mlr.intercept_
        treasury_coef = mlr.coef_[2]
        dividend_coef = mlr.coef_[0]
        earnings_coef = mlr.coef_[1]
        price_fairvalue = cls.shiller_df[['Date', 'Price', 'FairValue', 'Dividend', 'Earnings', 'P', 'D', 'E', 'Rate GS10']]
        price_fairvalue = price_fairvalue.rename(str.lower, axis='columns')
        price_fairvalue = price_fairvalue.rename(columns={'p': 'actualprice', 'd': 'actualdividend', 'e': 'actualearnings'})
        regression_data = RegressionData(price_fairvalue)
        coefficient_data = Coefficients('SP_500', mlr.intercept_, treasury_coef, earnings_coef, dividend_coef, datetime.now())
        file = open('ml_model_fitted.pkl', 'wb')
        pickle.dump(coefficient_data, file)
        pickle.dump(regression_data['price_fairvalue'], file)
        pickle.dump(cls.last_date, file)
        file.close()
        return {'coefficients': coefficient_data, 'historicaldata': regression_data['price_fairvalue'], 'lastdate': cls.last_date}

    @classmethod
    def get_ml_regression_data(cls):
        mlr = LinearRegression()
        x_training_data, x_test_data, y_training_data, y_test_data = train_test_split(cls.shiller_df[['Dividend', 'Earnings', 'Rate GS10']], cls.shiller_df['Price'], test_size=0.3)
        mlr.fit(x_training_data, y_training_data)
        predictions = mlr.predict(x_test_data)
        mean_absolute_error = metrics.mean_absolute_error(y_test_data, predictions)
        mean_squared_error = metrics.mean_squared_error(y_test_data, predictions)
        root_mean_squared_error = np.sqrt(mean_squared_error)
        score = mlr.score(x_training_data, y_training_data)
        cls.shiller_df['FairValue'] = cls.shiller_df.loc[:, 'Dividend'] * mlr.coef_[0] + \
            cls.shiller_df.loc[:, 'Earnings'] * mlr.coef_[1] + cls.shiller_df.loc[:, 'Rate GS10'] * mlr.coef_[2] + \
            mlr.intercept_
        treasury_coef = mlr.coef_[2]
        dividend_coef = mlr.coef_[0]
        earnings_coef = mlr.coef_[1]
        price_fairvalue = cls.shiller_df[['Date', 'Price', 'FairValue', 'Dividend', 'Earnings', 'P', 'D', 'E', 'Rate GS10']]
        price_fairvalue = price_fairvalue.rename(str.lower, axis='columns')
        price_fairvalue = price_fairvalue.rename(columns={'p': 'actualprice', 'd': 'actualdividend', 'e': 'actualearnings'})
        price_fairvalue['valuation'] = (price_fairvalue['price'] / price_fairvalue['fairvalue'] )
        regression_data = RegressionData(price_fairvalue)
        missing_data = RegressionData(cls.incomplete_data)
        coefficient_data = Coefficients('SP_500', mlr.intercept_, treasury_coef, earnings_coef, dividend_coef, datetime.now())
        file = open('../ml_model_regression.pkl', 'wb')
        pickle.dump(coefficient_data, file)
        pickle.dump(regression_data['price_fairvalue'], file)
        pickle.dump(cls.last_date, file)
        pickle.dump(missing_data, file)
        file.close()
        return {'coefficients': coefficient_data, 'historicaldata': regression_data['price_fairvalue'], 'lastdate': cls.last_date}



