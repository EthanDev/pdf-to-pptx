"""Read-only Google Drive fetcher for shared drives and private Drive files."""
import logging
import re
import time
from urllib.parse import parse_qs, urlsplit

import google.auth
from google.auth import impersonated_credentials
from google.auth.transport.requests import Request
import httpx

from fetch import FetchError

logging.getLogger('httpx').setLevel(logging.WARNING)
logging.getLogger('httpcore').setLevel(logging.WARNING)

_DRIVE_SCOPE = 'https://www.googleapis.com/auth/drive.readonly'
_FILE_ID_RE = re.compile(r'^[A-Za-z0-9_-]{10,128}$')
_FILE_PATH_RE = re.compile(r'^/file/d/([A-Za-z0-9_-]{10,128})(?:/|$)')
_PERMISSION_ERROR = (
    "Could not read that Google Drive file. Share the file or shared drive "
    "with the service's Drive reader account as Viewer, or use a public link."
)


def parse_drive_file_id(url: str) -> str | None:
    """Return the Drive file ID for a standard Drive file URL, or None."""
    try:
        parsed = urlsplit((url or '').strip())
    except ValueError:
        return None
    if parsed.scheme != 'https':
        return None
    host = (parsed.hostname or '').lower()
    if host == 'drive.google.com':
        match = _FILE_PATH_RE.match(parsed.path)
        if match:
            return match.group(1)
        if parsed.path in ('/open', '/uc'):
            ids = parse_qs(parsed.query).get('id', [])
            if len(ids) == 1 and _FILE_ID_RE.fullmatch(ids[0]):
                return ids[0]
    elif host == 'drive.usercontent.google.com' and parsed.path == '/download':
        ids = parse_qs(parsed.query).get('id', [])
        if len(ids) == 1 and _FILE_ID_RE.fullmatch(ids[0]):
            return ids[0]
    return None


def _drive_token(credentials=None, reader_email: str | None = None) -> str:
    if credentials is None:
        if reader_email:
            source, _ = google.auth.default(scopes=['https://www.googleapis.com/auth/cloud-platform'])
            credentials = impersonated_credentials.Credentials(
                source_credentials=source,
                target_principal=reader_email,
                target_scopes=[_DRIVE_SCOPE],
            )
        else:
            credentials, _ = google.auth.default(scopes=[_DRIVE_SCOPE])
    if not credentials.valid:
        credentials.refresh(Request())
    if not credentials.token:
        raise FetchError('Google Drive credentials could not be obtained.')
    return credentials.token


def fetch_drive_pdf(
    file_id: str,
    *,
    max_bytes: int = 50_000_000,
    timeout_s: float = 60,
    credentials=None,
    transport=None,
    reader_email: str | None = None,
) -> tuple[bytes, str]:
    """Download a PDF by Google Drive file ID (including Shared Drives)."""
    if not _FILE_ID_RE.fullmatch(file_id or ''):
        raise FetchError('Invalid Google Drive file ID.')
    deadline = time.monotonic() + timeout_s
    token = _drive_token(credentials=credentials, reader_email=reader_email)
    headers = {
        'Authorization': f'Bearer {token}',
        'Accept-Encoding': 'identity',
        'User-Agent': 'pdf-to-pptx/1',
    }
    base = f'https://www.googleapis.com/drive/v3/files/{file_id}'
    try:
        with httpx.Client(timeout=timeout_s, trust_env=False, transport=transport,
                          follow_redirects=False, headers=headers) as client:
            meta_resp = client.get(f'{base}?fields=name,mimeType,size&supportsAllDrives=true')
            if meta_resp.status_code in (403, 404):
                raise FetchError(_PERMISSION_ERROR)
            if meta_resp.status_code != 200:
                raise FetchError(f'Google Drive answered HTTP {meta_resp.status_code}.')
            meta = meta_resp.json()
            name = meta.get('name') or 'document.pdf'
            size_raw = meta.get('size')
            if size_raw is not None:
                try:
                    size = int(size_raw)
                except (TypeError, ValueError):
                    raise FetchError('Google Drive gave an invalid file size.') from None
                if size > max_bytes:
                    raise FetchError(f'The file is bigger than {max_bytes / 1_000_000:g} MB.')
            if time.monotonic() >= deadline:
                raise FetchError('The download took too long.')
            buf = bytearray()
            with client.stream('GET', f'{base}?alt=media&supportsAllDrives=true') as resp:
                if resp.status_code in (403, 404):
                    raise FetchError(_PERMISSION_ERROR)
                if resp.status_code != 200:
                    raise FetchError(f'Google Drive answered HTTP {resp.status_code}.')
                for chunk in resp.iter_bytes(65536):
                    if time.monotonic() >= deadline:
                        raise FetchError('The download took too long.')
                    if len(buf) + len(chunk) > max_bytes:
                        raise FetchError(f'The file is bigger than {max_bytes / 1_000_000:g} MB.')
                    buf.extend(chunk)
        if b'%PDF-' not in buf[:1024]:
            raise FetchError('The Google Drive file is not a PDF.')
        return bytes(buf), name
    except httpx.TimeoutException:
        raise FetchError('The download took too long.') from None
    except (httpx.HTTPError, ValueError) as exc:
        if isinstance(exc, FetchError):
            raise
        raise FetchError('Could not download the Google Drive file.') from None
