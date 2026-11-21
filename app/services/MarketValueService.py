import urllib.request as ul
from io import StringIO

import pandas as pd
import requests
from bs4 import BeautifulSoup as soup
from datetime import date

from app.shared.caching import cache
from app.models.MarketData import MarketData
from app.services.ShillerDataService import ShillerDataService


class MarketValueService:

    treasury_url = 'https://www.cnbc.com/quotes/US10Y'
    dividend_yield_url = 'https://www.multpl.com/s-p-500-dividend-yield'
    pe_ratio_url = 'https://www.multpl.com/s-p-500-pe-ratio'
    earnings_url = 'https://ycharts.com/indicators/sp_500_earnings_per_share_forward_estimate'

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
    @cache.cached(timeout=86400, key_prefix='future_earnings')
    def download_future_earnings(cls):
        header = {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/50.0.2661.75 Safari/537.36",
            "X-Requested-With": "XMLHttpRequest"
        }
        r = requests.get(cls.earnings_url, headers=header)
        df = pd.read_html(StringIO(r.text))
        df_new = df[5].merge(df[6], how='outer')
        df_new['FormattedDate'] = pd.to_datetime(df_new['Date'])
        df_new = df_new.sort_values(by='FormattedDate')
        df_new = df_new.reset_index(drop=True)
        today = date.today()

        future_eps = 0
        counter = 0
        latest_date = None

        # Filter rows before and after today
        before_today = df_new[df_new['FormattedDate'].dt.date < today]
        after_today = df_new[df_new['FormattedDate'].dt.date > today]

        # Get the trailing earnings
        trailing_values = before_today['Value'].tail(4)
        trailing_date = before_today['FormattedDate'].max().date()
        trailing_earnings = trailing_values.sum()

        # Get the last two values before today and the first two values after today
        blended_before = before_today.tail(2)
        blended_after = after_today.head(2)

        # Calculate the blended earnings by summing the selected values
        blended_earnings = blended_before['Value'].sum() + blended_after['Value'].sum()

        # Get the max date for the blended earnings
        blended_date = blended_after['FormattedDate'].max().date()

        # Filter out future earnings
        for index, row in df_new.iterrows():
            if row['FormattedDate'].date() > today and counter < 4:
                future_eps += row['Value']
                counter += 1
                latest_date = row['FormattedDate'].date()  # Update latest_date

        max_eps = df_new.sort_values(by='FormattedDate', ascending=False).head(4)['Value'].sum()
        max_date = df_new['FormattedDate'].max().date()

        earnings = {'trailing': trailing_earnings, 'trailing_date': trailing_date, 'future': future_eps, 'future_date': latest_date, 'max': max_eps, 'max_date': max_date,
                           'blended': blended_earnings, 'blended_date': blended_date}
        return earnings
