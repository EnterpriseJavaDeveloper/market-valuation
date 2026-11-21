import re
import urllib.request as ul

from bs4 import BeautifulSoup as soup
from datetime import datetime

from app.shared.caching import cache
from app.models.MarketData import MarketData
from app.services.FactSetEarningsService import FactSetEarningsService


class MarketValueService:

    treasury_url = 'https://www.cnbc.com/quotes/US10Y'
    dividend_yield_url = 'https://www.multpl.com/s-p-500-dividend-yield'
    dividend_url = 'https://www.multpl.com/s-p-500-dividend'
    dividend_growth_url = 'https://www.multpl.com/s-p-500-dividend-growth'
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

        # Read dividend from web
        page_soup = cls.get_page_soup(cls.dividend_url)
        dividend, dividend_timestamp = cls.get_web_data(page_soup, get_timestamp=True)
        dividend = float(dividend)

        # Read dividend growth from web
        page_soup = cls.get_page_soup(cls.dividend_growth_url)
        dividend_growth, dividend_growth_timestamp = cls.get_web_data(page_soup, get_timestamp=True)
        dividend_growth = float(dividend_growth[:-1])
        print(f"dividend growth timestamp: {dividend_growth_timestamp} dividend timestamp: {dividend_timestamp}")

        return MarketData(pe_ratio, div_yield, treasury_yield, dividend, dividend_timestamp, dividend_growth, dividend_growth_timestamp)

    @classmethod
    def get_page_soup(cls, url):
        req = ul.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        client = ul.urlopen(req)
        htmldata = client.read()
        client.close()
        return soup(htmldata, "html.parser")

    @classmethod
    def get_web_data(cls, pagesoup, get_timestamp=False):
        item_locator = pagesoup.find('div', id="current")
        if get_timestamp:
            # Extract the timestamp
            timestamp_locator = pagesoup.find('div', id="timestamp")
            ts = timestamp_locator.contents[0].text.strip()
            # Extract the date using regex
            match = re.search(r"([A-Za-z]+\s\d{4})", ts)
            if match:
                extracted_date = match.group(1)
                # Convert to a date object
                date_object = datetime.strptime(extracted_date, "%b %Y").date()
                print(date_object)
            else:
                print("No valid date found.")
            return item_locator.contents[2].text.strip(), date_object
        return item_locator.contents[2].text.strip()

    @classmethod
    def download_future_earnings(cls):
        # ycharts, the previous source, is now behind AWS WAF; FactSet's weekly
        # Earnings Insight report is fetchable with a plain HTTP request.
        return FactSetEarningsService.download_earnings()
