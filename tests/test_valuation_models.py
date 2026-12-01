import os
import pickle
import tempfile
import unittest
from unittest import mock

import numpy as np
import pandas as pd

from app.services.ShillerDataService import ShillerDataService
from app.services.valuation_models import (DEFAULT_MODEL, MODELS, LinearModel, LogModel,
                                           UnknownModelError, describe_models, get_model)


def _shiller_frame(price_fn, n=240, seed=0):
    """Synthetic Shiller rows whose price is exactly price_fn(dividend, earnings, yield)."""
    rng = np.random.default_rng(seed)
    dividend = rng.uniform(5, 90, n)
    earnings = rng.uniform(10, 300, n)
    gs10 = rng.uniform(1, 9, n)
    return pd.DataFrame({
        'Date': [f'{1900 + i // 12}/{i % 12 + 1:02d}/01' for i in range(n)],
        'Price': price_fn(dividend, earnings, gs10),
        'Dividend': dividend, 'Earnings': earnings, 'Rate GS10': gs10,
        'P': 1.0, 'D': 1.0, 'E': 1.0,
    })


class RegistryTest(unittest.TestCase):

    def test_default_is_linear(self):
        self.assertEqual(DEFAULT_MODEL, 'linear')
        self.assertIs(get_model(), MODELS['linear'])
        self.assertIs(get_model(''), MODELS['linear'])

    def test_lookup_ignores_case_and_spaces(self):
        self.assertIs(get_model(' LOG '), MODELS['log'])

    def test_describe_lists_every_model_with_one_default(self):
        described = describe_models()
        self.assertEqual(described['default'], DEFAULT_MODEL)
        self.assertEqual([m['name'] for m in described['models']], list(MODELS))
        self.assertEqual([m['name'] for m in described['models'] if m['default']], [DEFAULT_MODEL])
        for m in described['models']:
            self.assertTrue(m['label'] and m['description'])

    def test_unknown_model_names_the_choices(self):
        with self.assertRaisesRegex(UnknownModelError, "linear, log"):
            get_model('cubic')


class FitTest(unittest.TestCase):

    def test_linear_fit_recovers_coefficients(self):
        df = _shiller_frame(lambda d, e, y: -400 + 30 * d + 15 * e - 45 * y)
        c = LinearModel().fit(df)
        self.assertEqual(c.model, 'linear')
        for got, want in [(c.intercept, -400), (c.dividend, 30), (c.earnings, 15), (c.treasury, -45)]:
            self.assertAlmostEqual(got, want, places=6)

    def test_log_fit_recovers_coefficients(self):
        df = _shiller_frame(lambda d, e, y: np.exp(1.2 + 1.3 * np.log(d) + 0.35 * np.log(e) - 0.03 * y))
        c = LogModel().fit(df)
        self.assertEqual(c.model, 'log')
        for got, want in [(c.intercept, 1.2), (c.dividend, 1.3), (c.earnings, 0.35), (c.treasury, -0.03)]:
            self.assertAlmostEqual(got, want, places=6)

    def test_fit_is_repeatable(self):
        df = _shiller_frame(lambda d, e, y: 100 + 20 * d + 10 * e - 30 * y + np.sin(d) * 50)
        a, b = LinearModel().fit(df), LinearModel().fit(df)
        self.assertEqual((a.intercept, a.dividend, a.earnings, a.treasury),
                         (b.intercept, b.dividend, b.earnings, b.treasury))

    def test_fit_accepts_text_cells_like_the_parsed_sheet(self):
        df = _shiller_frame(lambda d, e, y: -400 + 30 * d + 15 * e - 45 * y)
        df[['Dividend', 'Earnings', 'Price']] = df[['Dividend', 'Earnings', 'Price']].astype(object)
        self.assertAlmostEqual(LinearModel().fit(df).dividend, 30, places=6)


class PriceTest(unittest.TestCase):

    def test_log_price_is_positive_and_scalar(self):
        c = LogModel().fit(_shiller_frame(lambda d, e, y: np.exp(1 + np.log(d) + 0.3 * np.log(e) - 0.02 * y)))
        price = LogModel().price(c, 80.0, 300.0, 4.5)
        self.assertIsInstance(price, float)
        self.assertGreater(price, 0)

    def test_log_model_rejects_non_positive_inputs(self):
        c = LogModel().fit(_shiller_frame(lambda d, e, y: np.exp(1 + np.log(d) + 0.3 * np.log(e) - 0.02 * y)))
        with self.assertRaisesRegex(ValueError, 'positive'):
            LogModel().price(c, 80.0, -5.0, 4.5)

    def test_price_works_on_series(self):
        df = _shiller_frame(lambda d, e, y: -400 + 30 * d + 15 * e - 45 * y)
        c = LinearModel().fit(df)
        prices = LinearModel().price(c, df['Dividend'], df['Earnings'], df['Rate GS10'])
        np.testing.assert_allclose(prices, df['Price'], rtol=1e-9)


class ModelFileTest(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, 'model.pkl')
        for attr, value in [('model_file', self.path),
                            ('shiller_df', _shiller_frame(lambda d, e, y: np.exp(1 + np.log(d) + 0.3 * np.log(e)))),
                            ('incomplete_data', pd.DataFrame({'x': [1]})),
                            ('last_date', '1919/12/01')]:
            p = mock.patch.object(ShillerDataService, attr, value)
            p.start()
            self.addCleanup(p.stop)

    def test_fit_models_saves_every_model_and_reloads(self):
        fitted = ShillerDataService.fit_models()
        self.assertEqual(set(fitted['models']), set(MODELS))
        history = fitted['models']['log']['historicaldata']
        self.assertEqual(list(history[0]), ['date', 'price', 'fairvalue', 'dividend', 'earnings',
                                            'actualprice', 'actualdividend', 'actualearnings', 'rate_gs10',
                                            'valuation'])
        reloaded = ShillerDataService._load_model_file()
        self.assertEqual(reloaded['lastdate'], '1919/12/01')
        self.assertEqual(reloaded['models']['log']['historicaldata'], history)

    def test_old_format_file_is_refit(self):
        with open(self.path, 'wb') as f:
            pickle.dump('coefficients', f)
            pickle.dump([], f)
        self.assertIsNone(ShillerDataService._load_model_file())

    def test_file_missing_a_registered_model_is_refit(self):
        ShillerDataService.fit_models()
        with open(self.path, 'rb') as f:
            stored = pickle.load(f)
        del stored['models']['log']
        with open(self.path, 'wb') as f:
            pickle.dump(stored, f)
        self.assertIsNone(ShillerDataService._load_model_file())

    def test_missing_file_is_refit(self):
        self.assertIsNone(ShillerDataService._load_model_file())


if __name__ == '__main__':
    unittest.main()
