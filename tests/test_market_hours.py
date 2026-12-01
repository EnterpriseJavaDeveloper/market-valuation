import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock
from zoneinfo import ZoneInfo

from flask import Flask

from app.models.StockQuote import StockQuote
from app.services import StockQuoteService as quote_module
from app.services.MarketHoursService import MarketHoursService, MarketStatus
from app.services.StockQuoteService import (OPEN_TTL_SECONDS, SETTLING_TTL_SECONDS, StockQuoteService)
from app.shared.caching import cache

NY = ZoneInfo('America/New_York')


def ny(*args):
    return datetime(*args, tzinfo=NY)


class MarketHoursTest(unittest.TestCase):

    def test_regular_session(self):
        self.assertFalse(MarketHoursService.is_open(ny(2026, 11, 23, 9, 29)))
        self.assertTrue(MarketHoursService.is_open(ny(2026, 11, 23, 9, 30)))
        self.assertTrue(MarketHoursService.is_open(ny(2026, 11, 23, 15, 59)))
        self.assertFalse(MarketHoursService.is_open(ny(2026, 11, 23, 16, 0)))

    def test_weekend_points_to_monday_open(self):
        status = MarketHoursService.status(ny(2026, 11, 21, 12, 0))
        self.assertFalse(status.is_open)
        self.assertEqual(status.next_open, ny(2026, 11, 23, 9, 30))
        self.assertEqual(status.last_close, ny(2026, 11, 20, 16, 0))

    def test_holiday_and_early_close(self):
        self.assertFalse(MarketHoursService.is_open(ny(2026, 11, 26, 11, 0)))  # Thanksgiving
        self.assertTrue(MarketHoursService.is_open(ny(2026, 11, 27, 12, 30)))
        self.assertFalse(MarketHoursService.is_open(ny(2026, 11, 27, 13, 30)))  # early close at 13:00
        self.assertEqual(MarketHoursService.status(ny(2026, 11, 27, 12, 30)).next_close, ny(2026, 11, 27, 13, 0))

    def test_accepts_any_timezone(self):
        self.assertTrue(MarketHoursService.is_open(datetime(2026, 11, 23, 15, 0, tzinfo=timezone.utc)))

    def test_calendar_is_rebuilt_outside_its_range(self):
        MarketHoursService.status(ny(2026, 11, 23, 10, 0))
        first = MarketHoursService._calendar
        self.assertTrue(MarketHoursService.is_open(ny(2029, 3, 1, 10, 0)))
        self.assertIsNot(MarketHoursService._calendar, first)


def _status(is_open, now, next_open, last_close):
    return MarketStatus(is_open=is_open, next_open=next_open, next_close=next_open + timedelta(hours=6, minutes=30),
                        last_close=last_close)


class CacheSecondsTest(unittest.TestCase):

    def test_open_market_refreshes_every_minute(self):
        now = ny(2026, 11, 23, 11, 0)
        self.assertEqual(StockQuoteService.cache_seconds(
            _status(True, now, ny(2026, 11, 24, 9, 30), ny(2026, 11, 20, 16, 0)), now), OPEN_TTL_SECONDS)

    def test_just_after_close_rechecks_for_final_bars(self):
        now = ny(2026, 11, 23, 16, 5)
        self.assertEqual(StockQuoteService.cache_seconds(
            _status(False, now, ny(2026, 11, 24, 9, 30), ny(2026, 11, 23, 16, 0)), now), SETTLING_TTL_SECONDS)

    def test_closed_market_keeps_quote_until_next_open(self):
        now = ny(2026, 11, 21, 12, 0)  # Saturday noon
        seconds = StockQuoteService.cache_seconds(
            _status(False, now, ny(2026, 11, 23, 9, 30), ny(2026, 11, 20, 16, 0)), now)
        self.assertEqual(seconds, int(timedelta(days=1, hours=21, minutes=30).total_seconds()))


class DownloadQuoteTest(unittest.TestCase):

    def setUp(self):
        app = Flask(__name__)
        app.config['CACHE_TYPE'] = 'SimpleCache'
        cache.init_app(app)
        ctx = app.app_context()
        ctx.push()
        self.addCleanup(ctx.pop)
        cache.clear()
        self.fetch = mock.patch.object(StockQuoteService, 'fetch_quote',
                                       side_effect=lambda t, p, i: StockQuote(1, 2, 0.5, len(t), ny(2026, 11, 20, 15, 59)))
        self.fetch.start()
        self.addCleanup(self.fetch.stop)
        status = mock.patch.object(quote_module.MarketHoursService, 'status', return_value=_status(
            False, ny(2026, 11, 21, 12, 0), ny(2026, 11, 23, 9, 30), ny(2026, 11, 20, 16, 0)))
        status.start()
        self.addCleanup(status.stop)

    def test_closed_market_fetches_once(self):
        for _ in range(5):
            StockQuoteService.download_quote('^GSPC', '1d', '1m')
        self.assertEqual(StockQuoteService.fetch_quote.call_count, 1)

    def test_each_ticker_has_its_own_cache_entry(self):
        gspc = StockQuoteService.download_quote('^GSPC', '1d', '1m')
        aapl = StockQuoteService.download_quote('AAPL', '1d', '1m')
        self.assertEqual((gspc['close'], aapl['close']), (5, 4))
        self.assertEqual(StockQuoteService.fetch_quote.call_count, 2)

    def test_quote_time_is_when_it_traded(self):
        quote = StockQuoteService.download_quote('^GSPC', '1d', '1m')
        self.assertEqual(quote['time'], ny(2026, 11, 20, 15, 59).strftime("%m/%d/%Y, %H:%M:%S"))


if __name__ == '__main__':
    unittest.main()
