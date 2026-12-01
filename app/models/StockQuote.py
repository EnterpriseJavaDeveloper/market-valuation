from datetime import datetime


class StockQuote(dict):
    open: float = 0
    high: float = 0
    low: float = 0
    close: float = 0

    def __init__(self, open, high, low, close, traded_at=None):
        """traded_at: when the quoted bar traded (defaults to now)."""
        self.open = open
        self.high = high
        self.low = low
        self.close = close
        traded_at = traded_at or datetime.now()
        dict.__init__(self, open=open, high=high, low=low, close=close,
                      time=traded_at.strftime("%m/%d/%Y, %H:%M:%S"))
