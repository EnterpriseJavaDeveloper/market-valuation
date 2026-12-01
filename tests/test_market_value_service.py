import unittest
import urllib.error
from datetime import date
from types import SimpleNamespace
from unittest import mock

from flask import Flask

from app.services import MarketValueService as mvs_module
from app.services.MarketValueService import MarketValueService
from app.shared.caching import cache


def cnbc_page(text):
    page = mock.Mock()
    page.find.return_value.contents = [text]
    return page


class RatiosTest(unittest.TestCase):

    def test_pe_and_yield_from_price_earnings_and_dividend(self):
        self.assertEqual(MarketValueService.ratios(6800.0, 250.0, 81.6), (27.2, 1.2))


class TreasuryYieldTest(unittest.TestCase):

    def setUp(self):
        patcher = mock.patch.object(mvs_module.ShillerDataService, 'latest_treasury_yield',
                                    return_value=(4.88, date(2026, 11, 1)))
        self.shiller = patcher.start()
        self.addCleanup(patcher.stop)

    def test_live_yield_from_cnbc(self):
        with mock.patch.object(MarketValueService, 'get_page_soup', return_value=cnbc_page('4.10%')):
            self.assertEqual(MarketValueService.treasury_yield(), 4.10)
        self.shiller.assert_not_called()

    def test_falls_back_to_shiller_when_cnbc_is_unreachable(self):
        refused = urllib.error.URLError(ConnectionRefusedError(10061, 'actively refused'))
        with mock.patch.object(MarketValueService, 'get_page_soup', side_effect=refused), \
                self.assertLogs(mvs_module.logger, 'WARNING') as logs:
            self.assertEqual(MarketValueService.treasury_yield(), 4.88)
        self.assertIn("Shiller's 2026-11", logs.output[0])

    def test_falls_back_to_shiller_when_cnbc_page_changes(self):
        page = mock.Mock()
        page.find.return_value = None  # the price element is gone
        with mock.patch.object(MarketValueService, 'get_page_soup', return_value=page), \
                self.assertLogs(mvs_module.logger, 'WARNING'):
            self.assertEqual(MarketValueService.treasury_yield(), 4.88)


class DownloadMarketValuesTest(unittest.TestCase):

    def test_no_third_party_ratio_scrape(self):
        """Only the Treasury page is scraped; P/E and yield come from the quote, FactSet and Shiller."""
        dividend = SimpleNamespace(dividend=81.6, growth_pct=5.0, as_of=date(2026, 9, 1))
        app = Flask(__name__)
        cache.init_app(app, config={'CACHE_TYPE': 'NullCache'})
        with app.app_context(), \
                mock.patch.object(MarketValueService, 'get_page_soup', return_value=cnbc_page('4.10%')) as scrape, \
                mock.patch.object(mvs_module.ShillerDataService, 'latest_dividend', return_value=dividend), \
                mock.patch.object(mvs_module.StockQuoteService, 'download_quote',
                                  return_value=SimpleNamespace(close=6800.0)), \
                mock.patch.object(MarketValueService, 'download_future_earnings', return_value={'trailing': 250.0}):
            data = MarketValueService.download_market_values()
        scrape.assert_called_once_with(MarketValueService.treasury_url)
        self.assertEqual((data.pe_ratio, data.div_yield, data.treasury_yield), (27.2, 1.2, 4.10))


if __name__ == '__main__':
    unittest.main()
