import threading
from datetime import datetime, timedelta

import yfinance as yf

from app.shared.caching import cache
from app.models.StockQuote import StockQuote
from app.services.MarketHoursService import MarketHoursService

# While the market is open, a quote is refreshed about once a minute (the
# scheduler asks every 60 seconds). After the close, the final quote is kept
# until the next open, except for a short window in which the data provider
# may still be publishing the last bars of the session.
OPEN_TTL_SECONDS = 55
SETTLING_TTL_SECONDS = 300
SETTLING_WINDOW = timedelta(minutes=15)

_fetch_lock = threading.Lock()


class StockQuoteService:

    @classmethod
    def download_quote(cls, tickers, period, interval):
        """The latest quote for one ticker, cached according to market hours."""
        key = f'quote:{tickers.upper()}:{period}:{interval}'
        quote = cache.get(key)
        if quote is not None:
            return quote
        # Serialize fetches so concurrent callers share one download.
        with _fetch_lock:
            quote = cache.get(key)
            if quote is None:
                quote = cls.fetch_quote(tickers, period, interval)
                cache.set(key, quote, timeout=cls.cache_seconds(MarketHoursService.status()))
        return quote

    @classmethod
    def cache_seconds(cls, status, now=None):
        """How long a quote fetched now stays valid."""
        if status.is_open:
            return OPEN_TTL_SECONDS
        now = now or datetime.now().astimezone()
        if now - status.last_close < SETTLING_WINDOW:
            return SETTLING_TTL_SECONDS
        return max(OPEN_TTL_SECONDS, int((status.next_open - now).total_seconds()))

    @classmethod
    def fetch_quote(cls, tickers, period, interval):
        if ',' in tickers:
            raise ValueError('quotes for several tickers at once are not supported')
        data = yf.download(tickers=tickers, period=period, interval=interval, auto_adjust=True, progress=False)
        if data.empty:
            raise RuntimeError(f'no quote data returned for {tickers}')
        latest = data.tail(1)
        # The bar's own time, so a quote fetched while the market is closed shows when it traded.
        traded_at = latest.index[-1].to_pydatetime().astimezone()
        return StockQuote(latest['Open'].values[0][0], latest['High'].values[0][0],
                          latest['Low'].values[0][0], latest['Close'].values[0][0], traded_at)
