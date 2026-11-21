"""Fair-value models the app can fit to the Shiller data and price with.

Each model fits the same inputs - real dividend, real earnings and the 10-year
treasury yield - to the real S&P 500 price, and stores its fit as a
Coefficients row tagged with the model's name. To add a model, subclass
ValuationModel and register an instance in MODELS.
"""
from abc import ABC, abstractmethod
from datetime import datetime

import numpy as np
import pandas as pd
from sklearn.linear_model import LinearRegression

from app.models.Coefficients import Coefficients

# Shiller columns the models are fit on.
DIVIDEND, EARNINGS, TREASURY, PRICE = 'Dividend', 'Earnings', 'Rate GS10', 'Price'


class UnknownModelError(ValueError):
    pass


class ValuationModel(ABC):
    name: str
    label: str
    description: str

    def fit(self, df):
        """Fit on every row of df (no random split, so refits are repeatable)."""
        regression = LinearRegression().fit(self._features(df[DIVIDEND], df[EARNINGS], df[TREASURY]),
                                            self._target(df[PRICE]))
        dividend, earnings, treasury = regression.coef_
        return Coefficients('S&P 500', float(regression.intercept_), float(treasury), float(earnings),
                            float(dividend), datetime.now(), model=self.name)

    def price(self, coefficients, dividend, earnings, treasury_yield):
        """Fair price for one set of inputs, or element-wise for arrays/Series."""
        raw = (coefficients.intercept
               + coefficients.dividend * self._transform(dividend)
               + coefficients.earnings * self._transform(earnings)
               + coefficients.treasury * np.asarray(treasury_yield, dtype=float))
        result = self._untransform(raw)
        return float(result) if np.ndim(result) == 0 else result

    def _features(self, dividend, earnings, treasury):
        return pd.DataFrame({'dividend': self._transform(dividend), 'earnings': self._transform(earnings),
                             'treasury': np.asarray(treasury, dtype=float)})

    @abstractmethod
    def _transform(self, values):
        """Applied to dividend and earnings before they enter the regression."""

    @abstractmethod
    def _target(self, price):
        """The regression's target, from price."""

    @abstractmethod
    def _untransform(self, raw):
        """Turns the regression's output back into a price."""


class LinearModel(ValuationModel):
    """price = intercept + d * dividend + e * earnings + t * yield"""
    name = 'linear'
    label = 'Linear'
    description = ('Price as a straight-line function of dividend, earnings and the 10-year yield, '
                   'fit on dollar amounts since 1900.')

    def _transform(self, values):
        return np.asarray(values, dtype=float)

    def _target(self, price):
        return np.asarray(price, dtype=float)

    def _untransform(self, raw):
        return raw


class LogModel(ValuationModel):
    """log(price) = intercept + d * log(dividend) + e * log(earnings) + t * yield

    Compares eras by percentage rather than dollar differences, and never gives
    a negative fair value. Dividend and earnings must be positive.
    """
    name = 'log'
    label = 'Log'
    description = ('Compares dividend and earnings by percentage rather than dollar amounts, '
                   'fit since 1900. Never gives a negative fair value.')

    def _transform(self, values):
        values = np.asarray(values, dtype=float)
        if (values <= 0).any():
            raise ValueError("the log model needs positive dividends and earnings")
        return np.log(values)

    def _target(self, price):
        return np.log(np.asarray(price, dtype=float))

    def _untransform(self, raw):
        return np.exp(raw)


MODELS = {m.name: m for m in (LinearModel(), LogModel())}
DEFAULT_MODEL = 'linear'


def describe_models():
    """The registered models, for clients choosing one (e.g. a model picker)."""
    return {
        'default': DEFAULT_MODEL,
        'models': [{'name': m.name, 'label': m.label, 'description': m.description,
                    'default': m.name == DEFAULT_MODEL} for m in MODELS.values()],
    }


def get_model(name=None):
    """The model registered under name; the default model when name is empty."""
    key = (name or DEFAULT_MODEL).strip().lower()
    try:
        return MODELS[key]
    except KeyError:
        raise UnknownModelError(
            f"unknown model {name!r}; choose one of: {', '.join(MODELS)}") from None
