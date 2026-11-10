"""Geometry-only planning for editable lines; no document-specific roles."""
from fonts import ink_bounds, measure


class UnsupportedLayout(ValueError):
    def __init__(self, reason, diagnostics):
        super().__init__('unsupported layout: ' + reason)
        self.layout_diagnostics = diagnostics


def ink_rectangle(group, factor, scale, quantized):
    """Actual shaped ink including inline advances and serialized tracking."""
    cursor = 0
    boxes = []
    for run in group['runs']:
        size = quantized(run, factor)
        spacing = round(run['tracking'] * size / run['size'] * 100) / 100
        left, low, right, high = ink_bounds(run['face'], run['text'], size, tracking=spacing)
        tracked = spacing * max(0, len(run['text']) - 1)
        if right > left and high > low:
            boxes.append((cursor + left, low, cursor + right, high))
        cursor += measure(run['face'], run['text'], size)[0] + tracked
    x, y = group['x'] * scale, group['baseline'] * scale
    if not boxes:
        return (x, y, x, y)
    return (x + min(b[0] for b in boxes), y - max(b[3] for b in boxes),
            x + max(b[2] for b in boxes), y - min(b[1] for b in boxes))


def _signature(group):
    keys = {(r['family'], r['bold'], r['size']) for r in group['runs']}
    return next(iter(keys)) if len(keys) == 1 else None


def _heading_components(groups):
    """Only adjacent, left-aligned, same-style heading lines share a factor.

    Baseline distance is bounded by font size. Equal baselines (columns) and
    distant same-style headings cannot link. Reject cross-block links when
    source block provenance is available.
    """
    parent = list(range(len(groups)))
    def root(i):
        while parent[i] != i:
            i = parent[i]
        return i
    for i, a in enumerate(groups):
        key = _signature(a)
        if key is None or key[2] < 18:
            continue
        for j, b in enumerate(groups):
            if j <= i or _signature(b) != key:
                continue
            if a.get('block') is not None and b.get('block') is not None and a['block'] != b['block']:
                continue
            gap = abs(b['baseline'] - a['baseline'])
            if abs(a['x'] - b['x']) <= max(1, key[2] * 0.05) and key[2] * 0.6 <= gap <= key[2] * 1.6:
                parent[root(j)] = root(i)
    components = {}
    for i in range(len(groups)):
        components.setdefault(root(i), []).append(i)
    return list(components.values())


def safe_box_width(group, factor, dimensions, quantized):
    """Reserve extra room for target renderer shaping and short labels."""
    width = dimensions(group['runs'], factor)[0]
    text = ''.join(r['text'] for r in group['runs'])
    short = len(text.strip()) <= 3
    floor = max(quantized(r, factor) for r in group['runs']) * 2.2 if short else 0
    return max(width * 1.10 + 2, floor)


def plan(groups, page_width, scale, dimensions, quantized):
    diagnostics = {'minimum_size_overflow': [], 'minimum_size_vertical_overflow': [],
                   'severe_shrink': [], 'line_fits': []}
    # The PDF bbox is usually ink, NOT a cell width. Begin at source size and
    # permit free-space expansion up to a vertically intersecting neighbor or
    # the page edge. Includes equal-baseline neighbors and independent columns.
    # Right-aligned short labels may need extra box space to their left, not
    # shrinkage or expansion beyond the card/page. Never shift past the source
    # container's left edge or across a same-baseline neighbor.
    for a in groups:
        text = ''.join(r['text'] for r in a['runs']).strip()
        container = a.get('container')
        left = container.x0 if container is not None else 0
        edge = a.get('container_right', page_width)
        if len(text) <= 6 and a['x'] > left + (edge-left) * .65:
            needed = safe_box_width(a, scale, dimensions, quantized) / scale
            shift = max(0, needed - (edge - a['x']))
            for b in groups:
                if b is not a and b['x'] < a['x'] and abs(b['baseline'] - a['baseline']) < max(r['size'] for r in a['runs']) * .5:
                    left = max(left, b['right'] + .5)
            a['x'] = max(left, a['x'] - shift)
    natural_ink = [ink_rectangle(g, scale, scale, quantized) for g in groups]
    for i, a in enumerate(groups):
        right = min(page_width, a.get('container_right', page_width)) * scale
        own = natural_ink[i]
        for j, b in enumerate(groups):
            if i == j or b['x'] <= a['x']:
                continue
            other = natural_ink[j]
            if min(own[3], other[3]) > max(own[1], other[1]):
                right = min(right, min(b['x'] * scale, other[0]) - 0.5)
        available = right - a['x'] * scale
        a['available'] = available
        def fits(factor):
            width = dimensions(a['runs'], factor)[0]
            ink = ink_rectangle(a, factor, scale, quantized)
            return safe_box_width(a, factor, dimensions, quantized) <= available and ink[2] <= right
        factor = scale
        if not fits(factor):
            lo, hi = 0.0, scale
            if not fits(lo):
                issue = {'available_width_pt': round(available, 3),
                         'reason': 'minimum 1pt text plus width safety cannot fit without crossing neighbor/page edge'}
                diagnostics['minimum_size_overflow'].append(issue)
                raise UnsupportedLayout(issue['reason'], diagnostics)
            for _ in range(24):
                mid = (lo + hi) / 2
                if fits(mid):
                    lo = mid
                else:
                    hi = mid
            factor = lo
        a['factor'] = factor
    components = _heading_components(groups)
    def synchronize():
        for component in components:
            factor = min(groups[i]['factor'] for i in component)
            for i in component:
                groups[i]['factor'] = factor
    synchronize()
    # Vertical fitting uses actual target ink intervals (not source bboxes).
    for _ in range(5):
        limits = [g['factor'] for g in groups]
        rectangles = [ink_rectangle(g, g['factor'], scale, quantized) for g in groups]
        dims = [dimensions(g['runs'], g['factor']) for g in groups]
        for i, a in enumerate(groups):
            for j, b in enumerate(groups):
                gap = (b['baseline'] - a['baseline']) * scale
                if gap <= 0:
                    continue
                ar, br = rectangles[i], rectangles[j]
                if min(ar[2], br[2]) <= max(ar[0], br[0]):
                    continue
                extent = -dims[i][4] + dims[j][3]
                if extent > gap - 0.5 and extent > 0:
                    ratio = max(0.0, (gap - 0.5) / extent)
                    limits[i] = min(limits[i], a['factor'] * ratio)
                    limits[j] = min(limits[j], b['factor'] * ratio)
        for g, factor in zip(groups, limits):
            g['factor'] = factor
        synchronize()
    # Report text below 80%; refuse anything below 70% of source size.
    # This threshold is about substituted layout shrink, not source small print.
    for g in groups:
        ratios = [quantized(r, g['factor']) / (r['size'] * scale) for r in g['runs']]
        ratio = min(ratios)
        item = {'minimum_size_ratio': round(ratio, 5),
                'source_sizes_pt': [r['size'] for r in g['runs']],
                'target_sizes_pt': [quantized(r, g['factor']) for r in g['runs']]}
        diagnostics['line_fits'].append(item)
        if ratio < 0.799:
            diagnostics['severe_shrink'].append(item)
    if any(item['minimum_size_ratio'] < .70 for item in diagnostics['severe_shrink']):
        raise UnsupportedLayout('readability limit: fitting requires less than 70% of source size; review severe_shrink diagnostics', diagnostics)
    rectangles = [ink_rectangle(g, g['factor'], scale, quantized) for g in groups]
    for i, a in enumerate(rectangles):
        for j in range(i + 1, len(rectangles)):
            b = rectangles[j]
            if min(a[2], b[2]) - max(a[0], b[0]) > 0.03 and min(a[3], b[3]) - max(a[1], b[1]) > 0.03:
                issue = {'reason': 'measured target ink collides after fitting (including equal baselines)'}
                diagnostics['minimum_size_vertical_overflow'].append(issue)
                raise UnsupportedLayout(issue['reason'], diagnostics)
    return diagnostics
