"""When the US stock market (NYSE) is open, including holidays and early closes."""
import logging
from dataclasses import dataclass
from datetime import datetime

import exchange_calendars as xcals
import pandas as pd

EXCHANGE = 'XNYS'

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MarketStatus:
    is_open: bool
    next_open: datetime
    next_close: datetime
    last_close: datetime

    def to_dict(self):
        return {'is_open': self.is_open, 'next_open': self.next_open.isoformat(),
                'next_close': self.next_close.isoformat(), 'last_close': self.last_close.isoformat()}


class MarketHoursService:

    _calendar = None

    @classmethod
    def status(cls, at=None):
        """Whether the market is open at `at` (default now), and its next open and close."""
        minute = pd.Timestamp(at or datetime.now().astimezone()).tz_convert('UTC').floor('min')
        calendar = cls._calendar_covering(minute)
        return MarketStatus(
            is_open=bool(calendar.is_open_on_minute(minute)),
            next_open=calendar.next_open(minute).to_pydatetime(),
            next_close=calendar.next_close(minute).to_pydatetime(),
            last_close=calendar.previous_close(minute).to_pydatetime(),
        )

    @classmethod
    def is_open(cls, at=None):
        return cls.status(at).is_open

    @classmethod
    def _calendar_covering(cls, minute):
        """The exchange calendar, rebuilt when `minute` nears the end of the dates it covers.

        A calendar covers about a year ahead of when it was built, so a
        long-running app needs a fresh one eventually.
        """
        calendar = cls._calendar
        if (calendar is None or minute + pd.Timedelta(days=14) > calendar.last_minute
                or minute - pd.Timedelta(days=14) < calendar.first_minute):
            day = minute.tz_localize(None).normalize()
            calendar = xcals.get_calendar(EXCHANGE, start=day - pd.Timedelta(days=30),
                                          end=day + pd.Timedelta(days=400))
            cls._calendar = calendar
            logger.info('Loaded %s calendar through %s', EXCHANGE, calendar.last_session.date())
        return calendar
