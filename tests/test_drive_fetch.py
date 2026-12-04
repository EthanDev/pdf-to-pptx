"""Offline tests for Google Drive URL parsing and Shared Drive API fetching."""
from pathlib import Path
import sys
import unittest

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import drive_fetch
import fetch


class _FakeCreds:
    valid = True
    token = 'fake-drive-token'

    def refresh(self, request):
        pass


class DriveFetchTests(unittest.TestCase):
    def test_parse_drive_file_id_variants_and_non_drive_urls(self):
        fid = '1XPMQJBJ2zxFY4bOfB8LXIL5IsoNTnXca'
        self.assertEqual(drive_fetch.parse_drive_file_id(f'https://drive.google.com/file/d/{fid}/view?usp=sharing'), fid)
        self.assertEqual(drive_fetch.parse_drive_file_id(f'https://drive.google.com/file/d/{fid}/edit'), fid)
        self.assertEqual(drive_fetch.parse_drive_file_id(f'https://drive.google.com/open?id={fid}'), fid)
        self.assertEqual(drive_fetch.parse_drive_file_id(f'https://drive.google.com/uc?export=download&id={fid}'), fid)
        self.assertEqual(drive_fetch.parse_drive_file_id(f'https://drive.usercontent.google.com/download?id={fid}'), fid)
        self.assertIsNone(drive_fetch.parse_drive_file_id('https://example.com/report.pdf'))
        self.assertIsNone(drive_fetch.parse_drive_file_id(f'http://drive.google.com/file/d/{fid}/view'))
        self.assertIsNone(drive_fetch.parse_drive_file_id('https://drive.google.com/drive/folders/' + fid))

    def test_fetch_drive_pdf_supports_all_drives_and_validates_pdf(self):
        seen = []

        def handler(request):
            seen.append((str(request.url), request.headers.get('authorization')))
            if 'alt=media' in str(request.url):
                return httpx.Response(200, content=b'%PDF-1.7\nbody')
            return httpx.Response(200, json={'name': 'Biscotte Audit.pdf', 'mimeType': 'application/pdf', 'size': '13'})

        data, name = drive_fetch.fetch_drive_pdf(
            '1XPMQJBJ2zxFY4bOfB8LXIL5IsoNTnXca',
            credentials=_FakeCreds(),
            transport=httpx.MockTransport(handler),
        )
        self.assertEqual(data, b'%PDF-1.7\nbody')
        self.assertEqual(name, 'Biscotte Audit.pdf')
        self.assertEqual(len(seen), 2)
        self.assertTrue(all('supportsAllDrives=true' in url for url, _ in seen))
        self.assertTrue(all(auth == 'Bearer fake-drive-token' for _, auth in seen))

    def test_fetch_drive_pdf_errors_cleanly_on_403_oversize_and_non_pdf(self):
        for status in (403, 404):
            transport = httpx.MockTransport(lambda req, s=status: httpx.Response(s))
            with self.assertRaisesRegex(fetch.FetchError, 'Viewer'):
                drive_fetch.fetch_drive_pdf('1XPMQJBJ2zxFY4bOfB8LXIL5IsoNTnXca', credentials=_FakeCreds(), transport=transport)

        oversize = httpx.MockTransport(lambda req: httpx.Response(200, json={'name': 'big.pdf', 'size': '200'}))
        with self.assertRaisesRegex(fetch.FetchError, 'bigger than'):
            drive_fetch.fetch_drive_pdf('1XPMQJBJ2zxFY4bOfB8LXIL5IsoNTnXca', max_bytes=100, credentials=_FakeCreds(), transport=oversize)

        def bad_body(req):
            if 'alt=media' in str(req.url):
                return httpx.Response(200, content=b'<html>not a pdf</html>')
            return httpx.Response(200, json={'name': 'not.pdf', 'size': '22'})

        with self.assertRaisesRegex(fetch.FetchError, 'not a PDF'):
            drive_fetch.fetch_drive_pdf('1XPMQJBJ2zxFY4bOfB8LXIL5IsoNTnXca', credentials=_FakeCreds(), transport=httpx.MockTransport(bad_body))


if __name__ == '__main__':
    unittest.main()
