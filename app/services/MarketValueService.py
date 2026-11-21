import urllib.request as ul

from bs4 import BeautifulSoup as soup

from app.shared.caching import cache
from app.models.MarketData import MarketData
from app.services.FactSetEarningsService import FactSetEarningsService
from app.services.ShillerDataService import ShillerDataService


class MarketValueService:

    treasury_url = 'https://www.cnbc.com/quotes/US10Y'
    dividend_yield_url = 'https://www.multpl.com/s-p-500-dividend-yield'
    pe_ratio_url = 'https://www.multpl.com/s-p-500-pe-ratio'

    @classmethod
    @cache.cached(timeout=86400, key_prefix='market_values')
    def download_market_values(cls):
        # Get Treasury yield from web
        page_soup = cls.get_page_soup(cls.treasury_url)
        treasury_yield = float(page_soup.find('span', {'class': 'QuoteStrip-lastPrice'}).contents[0][:-1])

        # Read dividend yield from web
        page_soup = cls.get_page_soup(cls.dividend_yield_url)
        div_yield = float(cls.get_web_data(page_soup)[:-1])

        # Read PE ratio from web
        page_soup = cls.get_page_soup(cls.pe_ratio_url)
        pe_ratio = float(cls.get_web_data(page_soup))

        # Dividend and its growth come from the Shiller data the regression is
        # fit on: it is monthly, while multpl's growth figure is annual and
        # can be up to a year old.
        dividend_data = ShillerDataService.latest_dividend()
        print(f"dividend: {dividend_data.dividend:.2f}, growth: {dividend_data.growth_pct:.2f}% "
              f"as of {dividend_data.as_of}")

        return MarketData(pe_ratio, div_yield, treasury_yield,
                          dividend_data.dividend, dividend_data.as_of,
                          dividend_data.growth_pct, dividend_data.as_of)

    @classmethod
    def get_page_soup(cls, url):
        req = ul.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        client = ul.urlopen(req)
        htmldata = client.read()
        client.close()
        return soup(htmldata, "html.parser")

    @classmethod
    def get_web_data(cls, pagesoup):
        item_locator = pagesoup.find('div', id="current")
        return item_locator.contents[2].text.strip()

    @classmethod
    def download_future_earnings(cls):
        # ycharts, the previous source, is now behind AWS WAF; FactSet's weekly
        # Earnings Insight report is fetchable with a plain HTTP request.
        return FactSetEarningsService.download_earnings()
