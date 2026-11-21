"""S&P 500 earnings figures from FactSet's weekly Earnings Insight report.

FactSet publishes the report as a PDF most Fridays at a predictable URL. The
dollar EPS figures in it are only in chart images, but the text states the
closing price, the trailing and forward 12-month P/E ratios and the analysts'
calendar-year growth projections, which is enough to derive every figure the
valuation needs:

- trailing EPS = closing price / trailing 12-month P/E
- forward EPS  = closing price / forward 12-month P/E
- blended EPS  = midpoint of trailing and forward (the 12 months centered on
  the report date)
- max EPS      = next calendar year's EPS. FactSet's forward 12-month EPS is
  the time-weighted blend of the current and next calendar years, so with w
  the fraction of the current year still to come and g next year's growth:
      forward = w * CY + (1 - w) * CY * (1 + g)
  which solves for CY, and next year = CY * (1 + g).

The P/E ratios are printed to one decimal, so derived figures carry roughly
+/-0.3% rounding error.
"""
import calendar
import re
import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from io import BytesIO

import pdfplumber
import requests
from dateutil.relativedelta import relativedelta

from app.shared.caching import cache

REPORT_URL = ("https://advantage.factset.com/hubfs/Website/Resources%20Section/"
              "Research%20Desk/Earnings%20Insight/EarningsInsight_{stamp}{suffix}.pdf")
# The report is usually published with an "A" suffix; try it before the bare name.
REPORT_SUFFIXES = ("A", "")
# Covers a skipped week (e.g. Thanksgiving) with room to spare.
REPORT_LOOKBACK_DAYS = 21

_download_lock = threading.Lock()


@dataclass(frozen=True)
class EarningsInsightReport:
    report_date: date
    closing_price: float
    forward_pe: float
    trailing_pe: float
    next_year: int
    next_year_growth_pct: float


class FactSetEarningsService:

    @classmethod
    def download_earnings(cls):
        # Serialize callers so concurrent startup jobs share one download: the
        # first fills the cache, the rest wait here and then get a cache hit.
        with _download_lock:
            return cls._download_earnings_cached()

    @classmethod
    @cache.cached(timeout=86400, key_prefix='factset_earnings')
    def _download_earnings_cached(cls):
        pdf_bytes = cls.fetch_latest_report()
        report = cls.parse_report(cls.extract_text(pdf_bytes))
        return cls.compute_earnings(report)

    @classmethod
    def report_as_of(cls, as_of):
        """The report that was newest on as_of, parsed."""
        return cls.parse_report(cls.extract_text(cls.fetch_latest_report(today=as_of)))

    @classmethod
    def fetch_latest_report(cls, today=None, session=None):
        """Download the newest report published on or before today."""
        today = today or date.today()
        http = session or requests
        tried = []
        for days_back in range(REPORT_LOOKBACK_DAYS + 1):
            stamp = (today - timedelta(days=days_back)).strftime('%m%d%y')
            for suffix in REPORT_SUFFIXES:
                url = REPORT_URL.format(stamp=stamp, suffix=suffix)
                response = http.get(url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=30)
                if response.status_code == 200 and response.content.startswith(b'%PDF'):
                    return response.content
                tried.append(response.status_code)
        raise RuntimeError(
            f"no FactSet Earnings Insight report found in the last {REPORT_LOOKBACK_DAYS} days "
            f"({len(tried)} URLs tried)")

    @classmethod
    def extract_text(cls, pdf_bytes):
        with pdfplumber.open(BytesIO(pdf_bytes)) as pdf:
            return '\n'.join(page.extract_text() or '' for page in pdf.pages)

    @classmethod
    def parse_report(cls, text):
        # Sentences wrap across lines in the extracted text; collapse whitespace
        # so each phrase can be matched as one string.
        text = re.sub(r'\s+', ' ', text)

        report_date = datetime.strptime(
            _search(r'([A-Z][a-z]+ \d{1,2}, \d{4})', text, 'report date'), '%B %d, %Y').date()
        next_year = report_date.year + 1
        growth_match = re.search(
            rf'For CY {next_year}, analysts are projecting (?:an )?earnings (growth|decline) of '
            rf'(\d+(?:\.\d+)?)%', text)
        if not growth_match:
            raise ValueError(f"FactSet report has no CY {next_year} earnings projection")
        growth = float(growth_match.group(2))
        if growth_match.group(1) == 'decline':
            growth = -growth

        return EarningsInsightReport(
            report_date=report_date,
            closing_price=float(_search(r'closing price of ([\d,]+\.\d+)', text,
                                        'closing price').replace(',', '')),
            forward_pe=float(_search(r'forward 12-month P/E ratio for the S&P 500 is (\d+\.\d+)',
                                     text, 'forward P/E')),
            trailing_pe=float(_search(r'trailing 12-month P/E ratio is (\d+\.\d+)', text,
                                      'trailing P/E')),
            next_year=next_year,
            next_year_growth_pct=growth,
        )

    @classmethod
    def compute_earnings(cls, report):
        """Earnings in the shape FairMarketValueService consumes."""
        trailing = report.closing_price / report.trailing_pe
        forward = report.closing_price / report.forward_pe

        current_year_end = date(report.report_date.year, 12, 31)
        days_in_year = 366 if calendar.isleap(report.report_date.year) else 365
        remaining = (current_year_end - report.report_date).days / days_in_year
        growth = report.next_year_growth_pct / 100
        current_year_eps = forward / (remaining + (1 - remaining) * (1 + growth))
        next_year_eps = current_year_eps * (1 + growth)

        return {
            'trailing': trailing, 'trailing_date': report.report_date,
            'future': forward, 'future_date': report.report_date + relativedelta(months=12),
            'blended': (trailing + forward) / 2,
            'blended_date': report.report_date + relativedelta(months=6),
            'max': next_year_eps, 'max_date': date(report.next_year, 12, 31),
        }


def _search(pattern, text, what):
    match = re.search(pattern, text)
    if not match:
        raise ValueError(f"FactSet report text has no {what} (pattern {pattern!r})")
    return match.group(1)
