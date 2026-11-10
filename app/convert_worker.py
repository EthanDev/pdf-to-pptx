"""Spawn entry point: read input, write deck, then publish the result."""
import json
import re
from pathlib import Path

import convert
from report_safety import safe_report as _safe_report


def _safe_error(exc):
    diagnostics = getattr(exc, 'layout_diagnostics', {})
    match = re.search(r'page (\d+):', str(exc))
    page = f' on page {min(int(match.group(1)), 9999)}' if match else ''
    if diagnostics.get('page_boundary_overflow'):
        return f'Unsupported layout{page}: replacement text crosses the visible page boundary. Move the source text inward or use preserve policy.'
    if diagnostics.get('severe_shrink'):
        return f'Unsupported layout{page}: text would need to shrink below 70% of its source size. Increase available space or use preserve policy.'
    if diagnostics.get('minimum_size_overflow'):
        return f'Unsupported layout{page}: text cannot fit at the 1pt minimum without crossing a neighbor or page edge. Use preserve policy or revise the source.'
    if diagnostics.get('minimum_size_vertical_overflow'):
        return f'Unsupported layout{page}: text overlaps another line after fitting. Use preserve policy or revise the source.'
    if str(exc) == 'Invalid font policy.':
        return 'Invalid font policy: choose preserve or poppins.'
    if 'font policy' in str(exc).lower():
        return f'The Poppins font policy cannot safely process text{page}; the source may contain unsupported glyphs or artwork.'
    # Existing non-layout conversion errors can contain parser data from a PDF.
    # Keep only known fixed messages; don't expose arbitrary source strings.
    message = str(exc)
    if message in ('The PDF is password protected.', 'The PDF has no pages.', 'PDF contains an unapplied redaction annotation; apply or remove it before conversion.'):
        return message
    return 'Could not convert the PDF. Check that the file is valid and within the configured page and size limits.'


def run(job_dir: str, limits: dict, font_policy: str = 'preserve'):
    if limits.get('parent_death'):
        from cloud_worker import parent_death
        parent_death(limits['expected_parent'])
    directory = Path(job_dir)
    try:
        if font_policy not in ('preserve', 'poppins'):
            raise convert.ConvertError('Invalid font policy.')
        opts = {key: limits[key] for key in ('max_pages', 'max_page_pt', 'max_page_pixels', 'max_pptx_mb')}
        deck, report = convert.convert((directory / 'in.pdf').read_bytes(), font_policy=font_policy, **opts)
        (directory / 'out.pptx').write_bytes(deck)
        result = {'ok': True, 'report': _safe_report(report)}
    except convert.ConvertError as exc:
        result = {'ok': False, 'error': _safe_error(exc)}
    except Exception:
        result = {'ok': False, 'error': 'The conversion stopped unexpectedly (it may have run out of memory or time).'}
    (directory / 'result.json').write_text(json.dumps(result), encoding='utf-8')
