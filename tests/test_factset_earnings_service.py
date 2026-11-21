import unittest
from datetime import date
from pathlib import Path

from app.services.FactSetEarningsService import EarningsInsightReport, FactSetEarningsService

# Phrases as they appear in the 2026-11-20 report, including the line wraps
# pdfplumber produces mid-sentence.
REPORT_TEXT = """EARNINGS INSIGHT
John Butters Media Questions/Requests
November 20, 2026
• Valuation: The forward 12-month P/E ratio for the S&P 500 is 17.1. This P/E ratio is below the 5-year average
For Q4 2026, analysts are projecting earnings growth of 28.9% and revenue growth of 14.3%.
For CY 2026, analysts are projecting earnings growth of 33.7% and revenue growth of 13.5%.
For CY 2027, analysts are projecting earnings growth of 16.4% and revenue growth of 10.0%.
The trailing 12-month P/E ratio is 22.9, which is below the 5-year average of 24.4 and below the 10-year average of 23.7.
The bottom-up target price for the S&P 500 is 9,099.54, which is 26.8% above the closing price of
7,175.83. At the sector
"""

# Report saved locally by hand; not committed (FactSet copyright).
LOCAL_REPORT = Path(__file__).resolve().parent.parent / 'EarningsInsight_112026A.pdf'


class ParseReportTest(unittest.TestCase):

    def test_reads_every_input_from_report_text(self):
        report = FactSetEarningsService.parse_report(REPORT_TEXT)
        self.assertEqual(report, EarningsInsightReport(
            report_date=date(2026, 11, 20), closing_price=7175.83, forward_pe=17.1,
            trailing_pe=22.9, next_year=2027, next_year_growth_pct=16.4))

    def test_projected_decline_is_negative_growth(self):
        text = REPORT_TEXT.replace(
            'For CY 2027, analysts are projecting earnings growth of 16.4%',
            'For CY 2027, analysts are projecting an earnings decline of 2.5%')
        self.assertEqual(FactSetEarningsService.parse_report(text).next_year_growth_pct, -2.5)

    def test_missing_phrase_names_what_is_missing(self):
        text = REPORT_TEXT.replace('trailing 12-month P/E ratio', 'trailing P/E')
        with self.assertRaisesRegex(ValueError, 'trailing P/E'):
            FactSetEarningsService.parse_report(text)

    def test_missing_next_year_projection_is_an_error(self):
        text = REPORT_TEXT.replace('For CY 2027', 'For CY 2028')
        with self.assertRaisesRegex(ValueError, 'CY 2027'):
            FactSetEarningsService.parse_report(text)

    @unittest.skipUnless(LOCAL_REPORT.exists(), 'local FactSet PDF not present')
    def test_real_pdf(self):
        text = FactSetEarningsService.extract_text(LOCAL_REPORT.read_bytes())
        self.assertEqual(FactSetEarningsService.parse_report(text),
                         FactSetEarningsService.parse_report(REPORT_TEXT))


class ComputeEarningsTest(unittest.TestCase):

    def setUp(self):
        self.earnings = FactSetEarningsService.compute_earnings(
            FactSetEarningsService.parse_report(REPORT_TEXT))

    def test_trailing_and_forward_from_pe(self):
        self.assertAlmostEqual(self.earnings['trailing'], 7175.83 / 22.9)
        self.assertAlmostEqual(self.earnings['future'], 7175.83 / 17.1)
        self.assertEqual(self.earnings['trailing_date'], date(2026, 11, 20))
        self.assertEqual(self.earnings['future_date'], date(2027, 11, 20))

    def test_blended_is_midpoint(self):
        self.assertAlmostEqual(self.earnings['blended'],
                               (self.earnings['trailing'] + self.earnings['future']) / 2)
        self.assertEqual(self.earnings['blended_date'], date(2027, 5, 20))

    def test_max_matches_factset_cy2027_estimate(self):
        # The report's chart shows CY 2027 bottom-up EPS of $428.14; the
        # derivation lands within 0.5% of it from text-only inputs.
        self.assertAlmostEqual(self.earnings['max'], 428.14, delta=428.14 * 0.005)
        self.assertEqual(self.earnings['max_date'], date(2027, 12, 31))

    def test_blended_close_to_factset_cy2026_estimate(self):
        # Chart shows CY 2026 bottom-up EPS of $366.76.
        self.assertAlmostEqual(self.earnings['blended'], 366.76, delta=366.76 * 0.005)


class _Response:
    def __init__(self, status_code, content=b''):
        self.status_code = status_code
        self.content = content


class _FakeSession:
    def __init__(self, available):
        self.available = available
        self.requested = []

    def get(self, url, **kwargs):
        self.requested.append(url.rsplit('/', 1)[1])
        name = url.rsplit('/', 1)[1]
        return _Response(200, b'%PDF-1.7 ' + name.encode()) if name in self.available \
            else _Response(404)


class FetchLatestReportTest(unittest.TestCase):

    def test_walks_back_to_most_recent_report(self):
        # Thanksgiving week: no Nov 27 report, so the Nov 20 edition is newest.
        session = _FakeSession({'EarningsInsight_112026A.pdf', 'EarningsInsight_111326A.pdf'})
        content = FactSetEarningsService.fetch_latest_report(today=date(2026, 11, 30), session=session)
        self.assertEqual(content, b'%PDF-1.7 EarningsInsight_112026A.pdf')
        self.assertEqual(session.requested[:2], ['EarningsInsight_113026A.pdf',
                                                 'EarningsInsight_113026.pdf'])

    def test_falls_back_to_unsuffixed_name(self):
        session = _FakeSession({'EarningsInsight_112026.pdf'})
        content = FactSetEarningsService.fetch_latest_report(today=date(2026, 11, 20), session=session)
        self.assertEqual(content, b'%PDF-1.7 EarningsInsight_112026.pdf')

    def test_html_error_page_is_not_a_report(self):
        class HtmlSession(_FakeSession):
            def get(self, url, **kwargs):
                return _Response(200, b'<html>Not found</html>')

        with self.assertRaisesRegex(RuntimeError, 'no FactSet Earnings Insight report'):
            FactSetEarningsService.fetch_latest_report(today=date(2026, 11, 20),
                                                       session=HtmlSession(set()))


if __name__ == '__main__':
    unittest.main()
