"""Conservative extraction of isolated vector underlines into editable text.

Never edit ambiguous artwork. Only simple filled rects or horizontal strokes
whose endpoints and color match a single contiguous source-text range qualify.
"""
import pymupdf


def find_underlines(page, lines):
    diagnostic = {'repaired': 0, 'ambiguous': 0, 'reason_counts': {}}
    def reject(reason):
        diagnostic['ambiguous'] += 1
        counts = diagnostic['reason_counts']
        counts[reason] = counts.get(reason, 0) + 1
    if page.first_annot is not None:
        reject('existing_annotations')
        return [], diagnostic
    if page.rotation or page.cropbox != page.mediabox:
        reject('rotated_or_cropped_page')
        return [], diagnostic
    drawings = page.get_drawings()
    # Nontrivial clips can turn a rectangular item into arbitrary artwork.
    extended = page.get_drawings(extended=True)
    if any(d['type'] == 'clip' and not pymupdf.Rect(d['scissor']).contains(page.rect) for d in extended):
        reject('nontrivial_clip')
        return [], diagnostic
    raw = page.get_text('rawdict')
    rawlines = [l for b in raw['blocks'] if b['type'] == 0 for l in b['lines']]
    rawlines_inh = None
    if any(any(s.get('_inhibit_spaces') for s in spans) for _, spans in lines):
        raw_inh = page.get_text('rawdict', flags=pymupdf.TEXTFLAGS_DICT | pymupdf.TEXT_INHIBIT_SPACES)
        rawlines_inh = [l for b in raw_inh['blocks'] if b['type'] == 0 for l in b['lines']]
    textlines = []
    for _, spans in lines:
        text = ''.join(s['text'] for s in spans)
        if not text:
            continue
        source_raw = rawlines_inh if (rawlines_inh is not None and any(s.get('_inhibit_spaces') for s in spans)) else rawlines
        matches = [l for l in source_raw if ''.join(c['c'] for s in l['spans'] for c in s['chars']) == text
                   and abs(l['spans'][0]['origin'][1] - spans[0]['origin'][1]) < .1
                   and abs(l['bbox'][0] - spans[0]['origin'][0]) < .5]
        if len(matches) != 1:
            continue
        chars = [c for s in matches[0]['spans'] for c in s['chars']]
        if len(chars) == len(text):
            textlines.append((spans, chars, text))
    traces = page.get_texttrace()
    images = [pymupdf.Rect(i['bbox']) for i in page.get_image_info()]
    accepted = []
    for drawing in drawings:
        items = drawing['items']
        if len(items) != 1:
            continue  # compound paths fail closed; no deletion attempted
        if items[0][0] == 're' and drawing['type'] == 'f':
            rect = pymupdf.Rect(items[0][1])
            graphic_color = drawing['fill']
            opacity = drawing.get('fill_opacity', 1)
            erase_rect = pymupdf.Rect(rect)
        elif items[0][0] == 'l' and drawing['type'] == 's':
            a, b = items[0][1:3]
            width = drawing.get('width', 0)
            if abs(a.y - b.y) > .01 or not .35 <= width <= 3 or drawing.get('dashes', '[] 0').replace(' ', '') != '[]0':
                continue
            rect = pymupdf.Rect(min(a.x,b.x), a.y-width/2, max(a.x,b.x), a.y+width/2)
            # MuPDF's stroked path containment expands by miter*width (default
            # miter limit 10); prove the larger removal region empty first.
            pad = 10 * width + .1
            erase_rect = pymupdf.Rect(rect.x0-pad, rect.y0-pad, rect.x1+pad, rect.y1+pad)
            if not page.rect.contains(erase_rect):
                reject('stroke_near_page_edge')
                continue
            graphic_color, opacity = drawing['color'], drawing.get('stroke_opacity', 1)
        else:
            continue
        if not (0.35 <= rect.height <= 3 and rect.width >= 6 and opacity >= .99):
            continue
        matches = []
        for spans, chars, text in textlines:
            size, baseline = spans[0]['size'], spans[0]['origin'][1]
            if not (.09 * size <= rect.y0 - baseline <= .40 * size and rect.height <= .12 * size):
                continue
            selected = [i for i, c in enumerate(chars) if rect.x0 <= (c['bbox'][0] + c['bbox'][2]) / 2 <= rect.x1]
            if len(selected) < 3 or selected != list(range(selected[0], selected[-1] + 1)):
                continue
            first, last = selected[0], selected[-1]
            if text[first].isspace() or text[last].isspace():
                continue
            tol = max(.8, .12 * size)
            if abs(rect.x0 - chars[first]['bbox'][0]) > tol or abs(rect.x1 - chars[last]['bbox'][2]) > tol:
                continue
            if any(s['color'] != spans[0]['color'] for s in spans):
                continue
            rgb = spans[0]['color']
            color = tuple(((rgb >> shift) & 255) / 255 for shift in (16, 8, 0))
            if graphic_color is None or any(abs(a-b) > .015 for a, b in zip(graphic_color, color)):
                continue
            # Require nearby content stream order and matching trace geometry.
            if not any(abs(t['seqno'] - drawing['seqno']) <= max(2, len(spans) + 1) and
                       t['bbox'][1] <= baseline <= t['bbox'][3] and
                       t['bbox'][0] < rect.x1 and t['bbox'][2] > rect.x0 for t in traces):
                continue
            matches.append((spans, first, last))
        if len(matches) != 1:
            reject('ambiguous_text_match' if matches else 'no_confident_text_match')
            continue
        # Only full-page solid backgrounds may encompass the region; any other
        # touching vector or image fails closed, including small covered artwork.
        probe = pymupdf.Rect(erase_rect.x0 - .1, erase_rect.y0 - .1, erase_rect.x1 + .1, erase_rect.y1 + .1)
        blocked = any(r.intersects(probe) for r in images)
        for other in drawings:
            if other is drawing:
                continue
            other_rect = pymupdf.Rect(other['rect'])
            if other.get('width'):
                other_rect += (-other['width'] / 2, -other['width'] / 2, other['width'] / 2, other['width'] / 2)
            if not other_rect.intersects(probe):
                continue
            is_background = (other['type'] == 'f' and len(other['items']) == 1 and
                             other['items'][0][0] == 're' and other_rect.contains(page.rect) and
                             other['seqno'] < drawing['seqno'])
            if not is_background:
                blocked = True
                break
        if blocked or any(a['rect'].intersects(rect) for a in accepted):
            reject('intersecting_graphic')
            continue
        spans, first, last = matches[0]
        accepted.append({'rect': rect, 'erase_rect': erase_rect, 'spans': spans, 'start': first, 'end': last + 1})
    # Multiple underlines in one line can only be used when disjoint.
    for item in accepted:
        offset = 0
        for span in item['spans']:
            length = len(span['text'])
            selected = set(range(max(0, item['start'] - offset), min(length, item['end'] - offset)))
            span.setdefault('_underline_chars', set()).update(selected)
            offset += length
    diagnostic['repaired'] = len(accepted)
    return accepted, diagnostic


def erase_underlines(page, candidates):
    if not candidates:
        return
    # Do not consume pre-existing annotations or apply their redactions.
    if page.first_annot is not None:
        raise ValueError('underline repair refuses pages with existing annotations')
    for item in candidates:
        page.add_redact_annot(item['erase_rect'], fill=False)
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                          graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
                          text=pymupdf.PDF_REDACT_TEXT_NONE)
