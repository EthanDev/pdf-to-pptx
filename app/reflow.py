"""Conservative single-line split where a clearly empty card slot exists."""
import pymupdf


def reflow(groups, page, scale, dimensions, safe_box_width):
    """Split only at a source space; otherwise retain original line positions.

    The next baseline must remain inside the same filled container and be
    clear of every other source text and non-background vector/image. This is
    intentionally narrow: never move other text or rewrite a baked divider.
    """
    drawings = page.get_drawings()
    images = [pymupdf.Rect(i['bbox']) for i in page.get_image_info()]
    for group in list(groups):
        rect = group.get('container')
        runs = group['runs']
        if rect is None or any(r.get('underline') for r in runs):
            continue
        available = (group['container_right'] - group['x']) * scale
        if safe_box_width(group, .8 * scale, dimensions, lambda r, f: max(1, int(r['size'] * f * 100) / 100)) <= available:
            continue
        text = ''.join(r['text'] for r in runs)
        if len(text) < 8:
            continue
        maxsize = max(r['size'] for r in runs)
        baseline = group['baseline'] + maxsize * 1.25
        if baseline + maxsize * .4 >= rect.y1 - 2:
            continue
        # Text-height conservative rectangle for the new line.
        slot = pymupdf.Rect(group['x'], baseline - maxsize * 1.1, group['container_right'], baseline + maxsize * .4)
        if any(pymupdf.Rect((b['x'], b['baseline'] - max(r['size'] for r in b['runs']) * 1.1,
                             b['right'], b['baseline'] + max(r['size'] for r in b['runs']) * .4)).intersects(slot)
               for b in groups if b is not group):
            continue
        if any(r.intersects(slot) for r in images):
            continue
        blocked = False
        for d in drawings:
            r = pymupdf.Rect(d['rect'])
            if d.get('width'):
                width = d['width'] / 2
                r = pymupdf.Rect(r.x0 - width, r.y0 - width, r.x1 + width, r.y1 + width)
            if not r.intersects(slot):
                continue
            # Only the enclosing card itself and full-page backgrounds are safe.
            if r == rect or (r.contains(page.rect) and d['type'] in ('f','fs')):
                continue
            blocked = True
            break
        if blocked:
            continue
        boundaries = [i+1 for i, ch in enumerate(text[:-1]) if ch.isspace() and not text[i+1].isspace()]
        choices = []
        for boundary in boundaries:
            left, right, pos = [], [], 0
            for run in runs:
                end = pos + len(run['text'])
                for dest, part in ((left, run['text'][:max(0, min(len(run['text']), boundary-pos))]),
                                   (right, run['text'][max(0, min(len(run['text']), boundary-pos)):])):
                    if part:
                        item = dict(run)
                        item['text'] = part
                        dest.append(item)
                pos = end
            if not left or not right:
                continue
            ga, gb = dict(group, runs=left), dict(group, runs=right, baseline=baseline)
            # A safe split must retain >=80% size on both new lines; planner
            # still verifies actual neighboring ink and all box-width limits.
            q = lambda r, f: max(1, int(r['size'] * f * 100) / 100)
            if max(safe_box_width(ga, .8*scale, dimensions, q), safe_box_width(gb, .8*scale, dimensions, q)) <= available:
                choices.append((max(dimensions(left, scale)[0], dimensions(right, scale)[0]), ga, gb))
        if choices:
            _, first, second = min(choices, key=lambda choice: choice[0])
            idx = groups.index(group)
            groups[idx:idx+1] = [first, second]
    return groups
