import unittest
from datetime import date
from types import SimpleNamespace
from unittest import mock

from flask import Flask

from app.services import MarketValueService as mvs_module
from app.services.MarketValueService import MarketValueService
from app.shared.caching import cache


class RatiosTest(unittest.TestCase):

    def test_pe_and_yield_from_price_earnings_and_dividend(self):
        self.assertEqual(MarketValueService.ratios(6800.0, 250.0, 81.6), (27.2, 1.2))


class DownloadMarketValuesTest(unittest.TestCase):

    def test_no_third_party_ratio_scrape(self):
        """Only the Treasury page is scraped; P/E and yield come from the quote, FactSet and Shiller."""
        treasury_page = mock.Mock()
        treasury_page.find.return_value.contents = ['4.10%']
        dividend = SimpleNamespace(dividend=81.6, growth_pct=5.0, as_of=date(2026, 9, 1))
        app = Flask(__name__)
        cache.init_app(app, config={'CACHE_TYPE': 'NullCache'})
        with app.app_context(), \
                mock.patch.object(MarketValueService, 'get_page_soup', return_value=treasury_page) as scrape, \
                mock.patch.object(mvs_module.ShillerDataService, 'latest_dividend', return_value=dividend), \
                mock.patch.object(mvs_module.StockQuoteService, 'download_quote',
                                  return_value=SimpleNamespace(close=6800.0)), \
                mock.patch.object(MarketValueService, 'download_future_earnings', return_value={'trailing': 250.0}):
            data = MarketValueService.download_market_values()
        scrape.assert_called_once_with(MarketValueService.treasury_url)
        self.assertEqual((data.pe_ratio, data.div_yield, data.treasury_yield), (27.2, 1.2, 4.10))


if __name__ == '__main__':
    unittest.main()
