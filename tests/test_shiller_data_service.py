import os
import tempfile
import unittest
from unittest import mock

from app.services.ShillerDataService import ShillerDataService, _OLE2_SIGNATURE

# Trimmed from shillerdata.com: the links are protocol-relative and carry an
# upload id and a ?ver= stamp that change with each upload.
PAGE = """<html><body>
<a href="//img1.wsimg.com/blobby/go/e5e77e0b/downloads/5da0722d/Fig3-1%20(1).xls?ver=1794837439406">Fig 3-1</a>
<a href="//img1.wsimg.com/blobby/go/e5e77e0b/downloads/249997aa/ie_data.xls?ver=1794837439406">Download</a>
</body></html>"""
DATA_URL = 'https://img1.wsimg.com/blobby/go/e5e77e0b/downloads/249997aa/ie_data.xls?ver=1794837439406'
XLS = _OLE2_SIGNATURE + b'spreadsheet bytes'


class _Response:
    def __init__(self, content=b'', text='', status_code=200):
        self.content, self.text, self.status_code = content, text, status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f'HTTP {self.status_code}')


class _Session:
    def __init__(self, responses):
        self.responses = responses
        self.requested = []

    def get(self, url, **kwargs):
        self.requested.append(url)
        return self.responses[url]


class FindDataUrlTest(unittest.TestCase):

    def test_picks_ie_data_link_and_makes_it_absolute(self):
        self.assertEqual(ShillerDataService.find_data_url(PAGE), DATA_URL)

    def test_missing_link_is_an_error(self):
        with self.assertRaisesRegex(RuntimeError, 'no ie_data.xls link'):
            ShillerDataService.find_data_url('<html><a href="/other.xls">x</a></html>')


class FetchDataFileTest(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, 'shiller.xls')
        patcher = mock.patch.object(ShillerDataService, 'file', self.path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _session(self, data_response):
        return _Session({ShillerDataService.shiller_page_url: _Response(text=PAGE),
                         DATA_URL: data_response})

    def test_downloads_linked_file(self):
        session = self._session(_Response(content=XLS))
        ShillerDataService.fetch_data_file(session=session)
        self.assertEqual(session.requested, [ShillerDataService.shiller_page_url, DATA_URL])
        with open(self.path, 'rb') as f:
            self.assertEqual(f.read(), XLS)
        self.assertFalse(os.path.exists(self.path + '.partial'))

    def test_non_xls_response_leaves_existing_file_untouched(self):
        with open(self.path, 'wb') as f:
            f.write(b'old data')
        session = self._session(_Response(content=b'<html>error page</html>'))
        with self.assertRaisesRegex(RuntimeError, 'did not return an .xls'):
            ShillerDataService.fetch_data_file(session=session)
        with open(self.path, 'rb') as f:
            self.assertEqual(f.read(), b'old data')

    def test_http_error_propagates(self):
        session = self._session(_Response(status_code=404))
        with self.assertRaisesRegex(RuntimeError, 'HTTP 404'):
            ShillerDataService.fetch_data_file(session=session)


if __name__ == '__main__':
    unittest.main()
