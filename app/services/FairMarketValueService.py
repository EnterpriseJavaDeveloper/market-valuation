import logging
from datetime import datetime, timedelta, date, time

from dateutil.relativedelta import relativedelta

from app.services.FactSetEarningsService import FactSetEarningsService
from app.services.MarketValueService import MarketValueService
from app.services.ShillerDataService import MonthNotFinal, ShillerDataService
from app.services.StockQuoteService import StockQuoteService
from app.services.valuation_models import MODELS, get_model
from app.shared.database import db
from app.models.Earnings import Earnings
from app.models.MarketData import MarketData
from app.models.StockValuation import StockValuation, StockEarningsModel
from flask import current_app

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
        month_end = month + relativedelta(months=1) - timedelta(days=1)
        try:
            market = ShillerDataService.month_market_data(month)
            dividend = ShillerDataService.latest_dividend(as_of=month)
            earnings_data = FactSetEarningsService.compute_earnings(FactSetEarningsService.report_as_of(month_end))
        except MonthNotFinal as e:
            current_app.logger.info(f'Waiting to value {month:%Y-%m}: {e}')
            return []
        except Exception:
            current_app.logger.exception(f'Could not gather inputs to value {month:%Y-%m}')
            return []
        stock_data = MarketData(
            pe_ratio=market.price / earnings_data['trailing'],
            div_yield=dividend.dividend / market.price * 100,
            treasury_yield=market.treasury_yield,
            dividend=dividend.dividend, dividend_timestamp=dividend.as_of,
            dividend_growth=dividend.growth_pct, dividend_growth_timestamp=dividend.as_of)

        saved = []
        for valuation_model in valuation_models:
            try:
                valuation = cls.value(stock_data, earnings_data, market.price, valuation_model,
                                      ShillerDataService.coefficients(valuation_model.name), month_end)
                db.session.add(_earnings_row(valuation, market.treasury_yield, market.price,
                                             datetime.combine(month, time()), valuation_model.name))
                db.session.commit()
                saved.append((month, valuation_model.name))
            except Exception:
                db.session.rollback()
                current_app.logger.exception(
                    f'Could not value {month:%Y-%m} for the {valuation_model.name} model')
        return saved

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
