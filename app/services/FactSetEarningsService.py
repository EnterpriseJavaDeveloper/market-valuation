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


# Reports occasionally leave out a figure the parser needs (two 2024 reports
# have no closing-price sentence); fall back to this many earlier reports.
REPORTS_TO_TRY = 3


@dataclass(frozen=True)
class EarningsInsightReport:
    report_date: date
    closing_price: float
    forward_pe: float
    trailing_pe: float
    next_year: int
    next_year_growth_pct: float
    # FactSet starts projecting next year's growth only around June. Before
    # then, next year is assumed to grow at the current year's projected rate.
    next_year_growth_assumed: bool = False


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
        return cls.compute_earnings(cls.report_as_of(date.today()))

    @classmethod
    def report_as_of(cls, as_of, session=None):
        """The newest report published on or before as_of that parses.

        Falls back to earlier reports (up to REPORTS_TO_TRY) when one lacks a
        figure the parser needs.
        """
        problems = []
        for report_date, pdf_bytes in cls.candidate_reports(as_of, session):
            try:
                return cls.parse_report(cls.extract_text(pdf_bytes))
            except ValueError as e:
                problems.append(f"{report_date:%Y-%m-%d}: {e}")
                if len(problems) >= REPORTS_TO_TRY:
                    break
        if not problems:
            raise RuntimeError(f"no FactSet Earnings Insight report found in the "
                               f"{REPORT_LOOKBACK_DAYS} days before {as_of:%Y-%m-%d}")
        raise ValueError("no usable FactSet report: " + "; ".join(problems))

    @classmethod
    def fetch_latest_report(cls, today=None, session=None):
        """Download the newest report published on or before today."""
        for _, pdf_bytes in cls.candidate_reports(today, session):
            return pdf_bytes
        raise RuntimeError(
            f"no FactSet Earnings Insight report found in the last {REPORT_LOOKBACK_DAYS} days")

    @classmethod
    def candidate_reports(cls, today=None, session=None):
        """Yield (publication date, PDF bytes) for each report in the lookback window, newest first."""
        today = today or date.today()
        http = session or requests
        for days_back in range(REPORT_LOOKBACK_DAYS + 1):
            day = today - timedelta(days=days_back)
            for suffix in REPORT_SUFFIXES:
                url = REPORT_URL.format(stamp=day.strftime('%m%d%y'), suffix=suffix)
                response = http.get(url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=30)
                if response.status_code == 200 and response.content.startswith(b'%PDF'):
                    yield day, response.content
                    break  # one report per day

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
        growth = _projected_growth(text, next_year)
        assumed = growth is None
        if assumed:
            growth = _projected_growth(text, report_date.year)
            if growth is None:
                raise ValueError(f"FactSet report has no CY {report_date.year} or CY {next_year} "
                                 f"earnings projection")

        return EarningsInsightReport(
            report_date=report_date,
            # The index's actual close, as in "...26.8% above the closing price of
            # 7,175.83". Anchored to that comparison because year-end issues also
            # forecast a "closing price of 6,678.18 in 12 months".
            closing_price=float(_search(r'(?:above|below) (?:the|yesterday[’\']s) closing price of ([\d,]+\.\d+)',
                                        text, 'closing price').replace(',', '')),
            forward_pe=float(_search(r'forward 12-month P/E ratio for the S&P 500 is (\d+\.\d+)',
                                     text, 'forward P/E')),
            trailing_pe=float(_search(r'trailing 12-month P/E ratio is (\d+\.\d+)', text,
                                      'trailing P/E')),
            next_year=next_year,
            next_year_growth_pct=growth,
            next_year_growth_assumed=assumed,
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


def _projected_growth(text, year):
    """Analysts' projected earnings growth for a calendar year, in percent, or None."""
    match = re.search(rf'For CY {year}, analysts are projecting (?:an )?earnings (growth|decline) of '
                      rf'(-?\d+(?:\.\d+)?)%', text)
    if not match:
        return None
    growth = float(match.group(2))
    return -abs(growth) if match.group(1) == 'decline' else growth


def _search(pattern, text, what):
    match = re.search(pattern, text)
    if not match:
        raise ValueError(f"FactSet report text has no {what} (pattern {pattern!r})")
    return match.group(1)
