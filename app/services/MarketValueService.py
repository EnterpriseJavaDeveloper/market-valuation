import logging
import urllib.request as ul

from bs4 import BeautifulSoup as soup

from app.shared.caching import cache
from app.models.MarketData import MarketData
from app.services.FactSetEarningsService import FactSetEarningsService
from app.services.ShillerDataService import ShillerDataService
from app.services.StockQuoteService import StockQuoteService

REQUEST_TIMEOUT_SECONDS = 30

logger = logging.getLogger(__name__)


class MarketValueService:

    treasury_url = 'https://www.cnbc.com/quotes/US10Y'

    @classmethod
    @cache.cached(timeout=86400, key_prefix='market_values')
    def download_market_values(cls):
        treasury_yield = cls.treasury_yield()

        # Dividend and its growth come from the Shiller data the regression is
        # fit on: it is monthly, while multpl's growth figure is annual and
        # can be up to a year old.
        dividend_data = ShillerDataService.latest_dividend()
        print(f"dividend: {dividend_data.dividend:.2f}, growth: {dividend_data.growth_pct:.2f}% "
              f"as of {dividend_data.as_of}")

        # P/E and dividend yield are computed from the app's own inputs (as the
        # monthly valuations are) rather than scraped from multpl.com, which
        # went offline in Nov 2026.
        price = StockQuoteService.download_quote('^GSPC', '1d', '1m').close
        trailing_earnings = cls.download_future_earnings()['trailing']
        pe_ratio, div_yield = cls.ratios(price, trailing_earnings, dividend_data.dividend)

        return MarketData(pe_ratio, div_yield, treasury_yield,
                          dividend_data.dividend, dividend_data.as_of,
                          dividend_data.growth_pct, dividend_data.as_of)

    @classmethod
    def treasury_yield(cls):
        """The live 10-year Treasury yield from CNBC, or Shiller's latest monthly
        figure if CNBC is unreachable or its page has changed."""
        try:
            page_soup = cls.get_page_soup(cls.treasury_url)
            return float(page_soup.find('span', {'class': 'QuoteStrip-lastPrice'}).contents[0].rstrip('%'))
        except Exception as error:  # network failure or an unexpected page layout
            treasury_yield, month = ShillerDataService.latest_treasury_yield()
            logger.warning(f'CNBC 10-year yield unavailable ({error!r}); using Shiller\'s '
                           f'{month:%Y-%m} average of {treasury_yield}%')
            return treasury_yield

    @staticmethod
    def ratios(price, trailing_earnings, dividend):
        """Trailing P/E and dividend yield (%) at a price, rounded as displayed."""
        return round(float(price / trailing_earnings), 2), round(float(dividend / price * 100), 2)

    @classmethod
    def get_page_soup(cls, url):
        req = ul.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with ul.urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS) as client:
            htmldata = client.read()
        return soup(htmldata, "html.parser")

    @classmethod
    def download_future_earnings(cls):
        # ycharts, the previous source, is now behind AWS WAF; FactSet's weekly
        # Earnings Insight report is fetchable with a plain HTTP request.
        return FactSetEarningsService.download_earnings()
