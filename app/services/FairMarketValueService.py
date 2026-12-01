import logging
from datetime import datetime, timedelta, date, time

from dateutil.relativedelta import relativedelta

from app.services.FactSetEarningsService import FactSetEarningsService
from app.services.MarketValueService import MarketValueService
from app.services.ShillerDataService import MonthNotFinal, ShillerDataService
from app.services.StockQuoteService import StockQuoteService
from app.services.valuation_models import MODELS, get_model
from app.shared.caching import cache
from app.shared.database import db
from app.models.Earnings import Earnings
from app.models.MarketData import MarketData
from app.models.StockValuation import StockValuation, StockEarningsModel
from flask import current_app
from sqlalchemy import func

logger = logging.getLogger()


class FairMarketValueService:

    @classmethod
    def calculate_fair_market_value(cls, model=None):
        """Today's valuation under the named model (the default model if None)."""
        valuation_model = get_model(model)
        stock_data = MarketValueService.download_market_values()
        stock_quote_data = StockQuoteService.download_quote('^GSPC', '1d', '1m')
        earnings_data = MarketValueService.download_future_earnings()
        current_app.logger.info(f'Current PE: {stock_data.pe_ratio}\tCurrent Price: {stock_quote_data.open}')
        return cls.value(stock_data, earnings_data, stock_quote_data.open, valuation_model,
                         ShillerDataService.coefficients(valuation_model.name), date.today())

    @classmethod
    def value(cls, stock_data, earnings_data, market_price, valuation_model, coefficients, as_of):
        """Fair value of the S&P 500 under each earnings measure, as of a date.

        The dividend is grown from its own date to each earnings measure's date
        at the monthly dividend growth rate; the model then prices each
        (dividend, earnings, treasury yield) combination.
        """
        monthly_growth = stock_data.dividend_growth / 12 / 100

        def dividend_at(when):
            return stock_data.dividend * (1 + monthly_growth) ** _months_between(when, stock_data.dividend_timestamp)

        def fair_price(dividend, earnings):
            return valuation_model.price(coefficients, dividend, earnings, stock_data.treasury_yield)

        measures = [
            ('trailing', as_of, "Trailing earnings"),
            ('future', earnings_data['future_date'], "Forward 12 month earnings"),
            ('blended', earnings_data['blended_date'], "Blending forward and trailing earnings"),
            ('max', earnings_data['max_date'], "Max forward earnings"),
        ]
        models = []
        for key, when, label in measures:
            earnings = earnings_data[key]
            price = fair_price(dividend_at(when), earnings)
            valued = cls.value_calculation(market_price, price)
            current_app.logger.info(f'{label}: earnings {earnings}, price {price}: '
                                    f'market is {valued["valued"]} by {valued["diff"]}%')
            models.append(StockEarningsModel(earnings, label, price, valued["valued"], valued["diff"]))

        return StockValuation(stock_data.dividend, *models)

    @classmethod
    def value_calculation(cls, market_open, calculated_price):
        if market_open > calculated_price:
            valued_string = "OVERVALUED"
            valued_diff = (market_open - calculated_price) / calculated_price * 100
        else:
            valued_string = "UNDERVALUED"
            valued_diff = (calculated_price - market_open) / calculated_price * 100
        return {"valued": valued_string, "diff": valued_diff}

    # The saved valuation history starts here (the app's first saved valuations
    # were in Nov 2023). Earlier months are covered by the Shiller history.
    first_valuation_month = date(2023, 11, 1)

    @classmethod
    def save_monthly_valuations(cls, today=None):
        """Save one valuation per registered model for each finished month that has none.

        Each month gets a single row per model, dated the 1st, so the saved
        history has a consistent monthly interval. A month is saved only once
        it has ended, valued with that month's data: Shiller's monthly average
        price and 10-year yield (the convention of the chart's Shiller history,
        whose points are also dated the 1st), the Shiller dividend for that
        month, and the FactSet report published by the month's last day.
        Months missed while the app was not running are filled the same way.
        """
        today = today or date.today()
        current_month = today.replace(day=1)
        month = cls.first_valuation_month
        saved = []
        while month < current_month:
            missing = [m for m in MODELS.values() if not cls._has_row_in_month(month, m.name)]
            if missing:
                saved += cls._save_month(month, missing)
            month += relativedelta(months=1)
        current_app.logger.info(f'Saved monthly valuations for: {[f"{m:%Y-%m} {n}" for m, n in saved]}')
        return saved

    @classmethod
    def _save_month(cls, month, valuation_models):
        """Value one month under each given model; returns the (month, model) pairs saved."""
        try:
            inputs = cls._month_inputs(month)
        except MonthNotFinal as e:
            current_app.logger.info(f'Waiting to value {month:%Y-%m}: {e}')
            return []
        except Exception:
            current_app.logger.exception(f'Could not gather inputs to value {month:%Y-%m}')
            return []

        saved = []
        for valuation_model in valuation_models:
            try:
                db.session.add(cls._month_row(month, inputs, valuation_model))
                db.session.commit()
                saved.append((month, valuation_model.name))
            except Exception:
                db.session.rollback()
                current_app.logger.exception(
                    f'Could not value {month:%Y-%m} for the {valuation_model.name} model')
        return saved

    @classmethod
    def _month_inputs(cls, month, require_final=True):
        """Inputs for valuing a finished month: (stock data, earnings data, Shiller market data)."""
        month_end = month + relativedelta(months=1) - timedelta(days=1)
        market = ShillerDataService.month_market_data(month, require_final=require_final)
        dividend = ShillerDataService.latest_dividend(as_of=month)
        earnings_data = FactSetEarningsService.compute_earnings(FactSetEarningsService.report_as_of(month_end))
        stock_data = MarketData(
            pe_ratio=market.price / earnings_data['trailing'],
            div_yield=dividend.dividend / market.price * 100,
            treasury_yield=market.treasury_yield,
            dividend=dividend.dividend, dividend_timestamp=dividend.as_of,
            dividend_growth=dividend.growth_pct, dividend_growth_timestamp=dividend.as_of)
        return stock_data, earnings_data, market

    @classmethod
    def _month_row(cls, month, inputs, valuation_model):
        """An (unsaved) earnings row valuing a finished month under one model."""
        stock_data, earnings_data, market = inputs
        month_end = month + relativedelta(months=1) - timedelta(days=1)
        valuation = cls.value(stock_data, earnings_data, market.price, valuation_model,
                              ShillerDataService.coefficients(valuation_model.name), month_end)
        return _earnings_row(valuation, market.treasury_yield, market.price,
                             datetime.combine(month, time()), valuation_model.name)

    @classmethod
    def provisional_valuations(cls, model=None, today=None):
        """Unsaved rows from the model's last saved month through the current month.

        Months are saved only once they are over and final, so the saved
        history trails today. These rows fill the gap for display, marked
        provisional and never stored:
        - a finished month not yet saved (Shiller's average for it may still be
          partial) is valued the same way as a saved month;
        - the current month is valued live, as the dashboard is, and dated the 1st.
        """
        valuation_model = get_model(model)
        today = today or date.today()
        current_month = today.replace(day=1)
        last_saved = db.session.query(func.max(Earnings.event_time)).filter(
            Earnings.model == valuation_model.name).scalar()
        month = (last_saved.date().replace(day=1) + relativedelta(months=1)) if last_saved else current_month

        rows = []
        while month < current_month:
            try:
                rows.append(cls._month_row(month, cls._provisional_month_inputs(month), valuation_model))
            except Exception:
                current_app.logger.exception(f'Could not value {month:%Y-%m} provisionally')
            month += relativedelta(months=1)
        try:
            stock_data = MarketValueService.download_market_values()
            quote = StockQuoteService.download_quote('^GSPC', '1d', '1m')
            valuation = cls.calculate_fair_market_value(valuation_model.name)
            rows.append(_earnings_row(valuation, stock_data.treasury_yield, quote.close,
                                      datetime.combine(current_month, time()), valuation_model.name))
        except Exception:
            current_app.logger.exception(f'Could not value {current_month:%Y-%m} provisionally')
        for row in rows:
            row.provisional = True
        return rows

    @classmethod
    def _provisional_month_inputs(cls, month):
        """_month_inputs without requiring final data, cached for an hour: they
        include that month's FactSet report download and are asked for on every
        history request until the month is saved."""
        key = f'provisional_month_inputs:{month:%Y-%m}'
        inputs = cache.get(key)
        if inputs is None:
            inputs = cls._month_inputs(month, require_final=False)
            cache.set(key, inputs, timeout=3600)
        return inputs

    @classmethod
    def _has_row_in_month(cls, month, model):
        next_month = month + relativedelta(months=1)
        return Earnings.query.filter(Earnings.model == model,
                                     Earnings.event_time >= month,
                                     Earnings.event_time < next_month).first() is not None


def _months_between(later, earlier):
    delta = relativedelta(later, earlier)
    return delta.years * 12 + delta.months


def _earnings_row(valuation, treasury_yield, market_price, event_time, model):
    return Earnings(float(valuation.current_earnings.earnings),
                    float(valuation.current_earnings.calculated_price),
                    float(valuation.future_earnings.earnings),
                    float(valuation.blended_earnings.earnings),
                    float(valuation.max_earnings.earnings),
                    float(valuation.future_earnings.calculated_price),
                    float(valuation.blended_earnings.calculated_price),
                    float(valuation.max_earnings.calculated_price),
                    float(treasury_yield), float(valuation.dividend), float(market_price),
                    event_time, model=model)
