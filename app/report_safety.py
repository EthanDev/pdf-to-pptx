"""Bounded, source-text-free report serialization for every API boundary."""
import math

FONT_NAMES = {'Poppins', 'IBM Plex Mono', 'Noto Sans Symbols', 'Noto Sans Symbols 2', 'Arial', 'Helvetica', 'Times New Roman', 'Courier New'}
REASONS = {'rotated_or_cropped_page', 'existing_annotations', 'nontrivial_clip', 'stroke_near_page_edge', 'ambiguous_text_match', 'no_confident_text_match', 'intersecting_graphic'}
WARNINGS = {
    'rotated or overlapping text line': 'Some rotated or overlapping text remains in the background.',
    'looks scanned': 'Some pages appear scanned and remain picture-only.',
    'no editable text found': 'Some pages have no editable text and remain picture-only.',
    'background reduced': 'Some background images were reduced to meet limits.',
    'Fonts are not embedded': 'Some fonts are not embedded; readers may substitute them.',
    'Poppins policy maps descriptor': 'Poppins substitutes regular/bold faces and normalizes italics; IBM Plex Mono is retained. Fits below 80% are reported and fits below 70% fail.',
    'readability reductions': 'Some text was reduced below 80% of source size to fit; review the output.',
    'without a detected visual container': 'Some text expanded without a detected visual container; inspect artwork clearance.',
    'Full bundled TrueType fonts': 'Bundled TrueType faces are embedded for compatible readers. Google Slides ignores embedded fonts. Verify all output visually.',
}


def _number(v, maximum=1000000):
    if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
        return max(0, min(maximum, v))
    return 0


def safe_report(report):
    """Allowlist only known fields and values; no extracted strings/URLs."""
    result = {}
    for key in ('pages', 'text_boxes'):
        if key in report:
            result[key] = _number(report[key])
    result['picture_only_pages'] = [_number(v, 9999) for v in report.get('picture_only_pages', [])[:200]]
    result['slide_size_pt'] = [_number(v, 4032) for v in report.get('slide_size_pt', [])[:2]]
    result['fonts'] = sorted({f for f in report.get('fonts', []) if isinstance(f, str) and f in FONT_NAMES})[:10]
    result['warnings'] = list(dict.fromkeys(safe for marker, safe in WARNINGS.items() if any(isinstance(w, str) and (marker in w or w == safe) for w in report.get('warnings', [])[:500])))
    if report.get('font_policy') in ('preserve', 'poppins'):
        result['font_policy'] = report['font_policy']
    if report.get('layout_version') in ('poppins-lines-v4', 'poppins-lines-v5'):
        result['layout_version'] = report['layout_version']
    if 'font_embedding' in report:
        embedding = report['font_embedding']
        allowed_files = {'poppins-400.ttf', 'poppins-700.ttf', 'plexmono-400.ttf', 'plexmono-700.ttf', 'NotoSansSymbols-Regular.ttf', 'NotoSansSymbols2-Regular.ttf'}
        result['font_embedding'] = {'embedded': [{'family': e['family'], 'style': e['style'], 'file': e['file']} for e in embedding.get('embedded', [])[:10]
            if e.get('family') in FONT_NAMES and e.get('style') in ('regular', 'bold') and e.get('file') in allowed_files], 'missing': []}
    if 'layout_diagnostics' in report:
        result['layout_diagnostics'] = []
        for p in report['layout_diagnostics'][:200]:
            fits = p.get('line_fits', [])
            underline = p.get('underline_repair', {})
            reasons = underline.get('reason_counts', {})
            result['layout_diagnostics'].append({
                'page': _number(p.get('page'), 9999),
                'lines': len(fits) if 'line_fits' in p and isinstance(fits, list) else _number(p.get('lines')),
                'min_size_ratio': min((_number(f.get('minimum_size_ratio'), 10) for f in fits), default=_number(p.get('min_size_ratio', 1), 10)),
                'severe_shrink_count': len(p['severe_shrink']) if 'severe_shrink' in p else _number(p.get('severe_shrink_count')),
                'overflow_count': len(p['minimum_size_overflow']) if 'minimum_size_overflow' in p else _number(p.get('overflow_count')),
                'collision_count': len(p['minimum_size_vertical_overflow']) if 'minimum_size_vertical_overflow' in p else _number(p.get('collision_count')),
                'page_boundary_overflow_count': len(p['page_boundary_overflow']) if 'page_boundary_overflow' in p else _number(p.get('page_boundary_overflow_count')),
                'unbounded_expansion_count': _number(p.get('unbounded_expansion_count')),
                'underline_repair': {'repaired': _number(underline.get('repaired')), 'ambiguous': _number(underline.get('ambiguous')),
                    'reason_counts': {k: _number(v) for k, v in reasons.items() if k in REASONS}},
            })
    return result
