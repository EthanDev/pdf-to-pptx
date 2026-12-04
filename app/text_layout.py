"""Opt-in editable line layout: contiguous styled runs, never per-run boxes."""
import math
import regex
import pymupdf
from pptx.dml.color import RGBColor
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE
from pptx.util import Emu, Pt
from fonts import face_for, measure, ink_bounds, span_style, set_typefaces, apply_text_alpha


def contiguous_lines(lines):
    """Split only genuine source gaps/columns, preserving extraction order.

    PyMuPDF usually already separates columns. Also guard against a single
    extracted line containing independently positioned labels or baselines.
    Tiny rounding gaps at a style transition must not become fixed offsets,
    while word-sized gaps between non-whitespace spans preserve a space.
    """
    groups = []
    for _, spans in lines:
        group = []
        for sp in spans:
            if not sp['text']:
                continue
            if group:
                prev = group[-1]
                gap = sp['origin'][0] - prev['bbox'][2]
                same_baseline = abs(sp['origin'][1] - prev['origin'][1]) <= 0.25
                max_size = max(sp['size'], prev['size'])
                if not same_baseline or gap > max_size * 0.45 or gap < -max_size * 0.2:
                    groups.append(group)
                    group = []
                elif (gap >= max_size * 0.14 and not prev['text'][-1].isspace()
                        and not sp['text'][0].isspace()):
                    space = dict(prev)
                    space['text'] = ' '
                    space['origin'] = (prev['bbox'][2], prev['origin'][1])
                    space['bbox'] = (prev['bbox'][2], prev['bbox'][1], sp['origin'][0], prev['bbox'][3])
                    prev_ul = prev.get('_underline_chars', set())
                    next_ul = sp.get('_underline_chars', set())
                    if (len(prev['text']) - 1) in prev_ul and 0 in next_ul:
                        space['_underline_chars'] = {0}
                    else:
                        space.pop('_underline_chars', None)
                    group.append(space)
            group.append(sp)
        if group:
            groups.append(group)
    return [g for g in groups if ''.join(s['text'] for s in g).strip()]


def _runs(page, spans):
    runs = []
    for sp in spans:
        original_family, original_bold = span_style(page.parent, sp)
        primary = face_for(original_family, original_bold)
        # Select a face for a whole Unicode grapheme, never splitting combining
        # sequences. Unsupported clusters fail closed instead of silent tofu.
        chunks = []
        for match in regex.finditer(r'\X', sp['text']):
            cluster = match.group()
            family, bold, face = original_family, original_bold, primary
            try:
                measure(face, cluster, sp['size'])
            except ValueError:
                for fallback in ('Noto Sans Symbols 2', 'Noto Sans Symbols'):
                    family, bold, face = fallback, False, face_for(fallback)
                    try:
                        measure(face, cluster, sp['size'])
                        break
                    except ValueError:
                        continue
                else:
                    raise ValueError('font policy cannot render an unsupported Unicode grapheme') from None
            underlined = all(i in sp.get('_underline_chars', set()) for i in range(match.start(), match.end()))
            key = (family, bold, underlined)
            if chunks and chunks[-1][0] == key:
                chunks[-1][1] += cluster
            else:
                chunks.append([key, cluster, face])
        tracking = 0.0
        if original_family == 'IBM Plex Mono' and len(sp['text']) > 1:
            source_width = sum(measure(face, text, sp['size'])[0] for _, text, face in chunks)
            tracking = max(-0.05 * sp['size'], (sp['bbox'][2] - sp['bbox'][0] - source_width) / (len(sp['text']) - 1))
        for (fam, bold, underlined), text, face in chunks:
            runs.append({'text': text, 'family': fam, 'bold': bold, 'size': sp['size'],
                         'color': sp['color'], 'alpha': sp.get('alpha', 255),
                         'tracking': tracking if fam == original_family else 0.0,
                         'face': face, 'underline': underlined})
    return runs


def _quantized(run, factor):
    return max(1.0, math.floor(run['size'] * factor * 100 + 1e-7) / 100)


def _dimensions(runs, factor):
    width, ascent, descent, high, low = 0, 0, 0, 0, 0
    for run in runs:
        size = _quantized(run, factor)
        w, a, d = measure(run['face'], run['text'], size)
        spacing = round(run['tracking'] * size / run['size'] * 100) / 100
        w += spacing * max(0, len(run['text']) - 1)
        _, bottom, _, top = ink_bounds(run['face'], run['text'], size)
        width += w
        ascent, descent = max(ascent, a), max(descent, d)
        high, low = max(high, top), min(low, bottom)
    return width, ascent, descent, high, low


def _underline_candidates(page, groups, scale):
    """Diagnostics only: background strokes are not moved or synthesized."""
    strokes = []
    for drawing in page.get_drawings():
        for item in drawing['items']:
            if item[0] == 'l':
                a, b = item[1:3]
                if abs(a.y - b.y) < 0.3 and abs(a.x - b.x) > 5:
                    strokes.append((min(a.x, b.x), max(a.x, b.x), a.y))
            elif item[0] == 're':
                rect = item[1]
                if rect.height <= 2 and rect.width > 5:
                    strokes.append((rect.x0, rect.x1, (rect.y0 + rect.y1) / 2))
    matches = []
    for group in groups:
        x, y, right = group['x'], group['baseline'], group['right']
        for left, end, stroke_y in strokes:
            if 0 <= stroke_y - y <= max(r['size'] for r in group['runs']) * 0.35 and abs(left - x) < 2 and abs(end - right) < 4:
                matches.append({'text': ''.join(r['text'] for r in group['runs']),
                                'source_extent_pt': round(end - left, 3),
                                'target_advance_pt': round(_dimensions(group['runs'], group['factor'])[0] / scale, 3)})
    return matches


def add_lines(slide, page, lines, scale, ox, oy, fonts, faces):
    """Plan source-size text in measured free cells before emitting any boxes.

    Unsafe layouts and fits below 70% fail explicitly, including minimum-font
    and same-baseline collisions. Fits below 80% are reported. Original PDF ink
    bboxes are not cell widths.
    """
    from line_fit import plan, safe_box_width, ink_rectangle, UnsupportedLayout
    from visual_bounds import assign_containers
    from reflow import reflow
    groups = []
    for spans in contiguous_lines(lines):
        runs = _runs(page, spans)
        x, baseline = spans[0]['origin']
        right = max(s['bbox'][2] for s in spans)
        groups.append({'runs': runs, 'x': x, 'baseline': baseline, 'right': right,
                       'width': max(0.01, right - x), 'block': spans[0].get('_block_id')})
    assign_containers(page, groups)
    reflow(groups, page, scale, _dimensions, safe_box_width)
    diagnostics = plan(groups, page.cropbox.width, scale, _dimensions, _quantized)
    # Extracted coordinates are crop-relative, unrotated PDF coordinates.
    # Map the actual shaped target ink through the same page rotation used by
    # the textbox before checking the visible cropped page, at slide scale.
    # Fail before emitting shapes: moving baselines could collide with artwork.
    for group in groups:
        ink = ink_rectangle(group, group['factor'], scale, _quantized)
        rect = pymupdf.Rect(*(value / scale for value in ink))
        visible = rect * page.rotation_matrix
        limit = page.rect
        tolerance = .0001 / scale  # only float/EMU rounding, not a clipping allowance
        if (visible.x0 < limit.x0 - tolerance or visible.y0 < limit.y0 - tolerance or
                visible.x1 > limit.x1 + tolerance or visible.y1 > limit.y1 + tolerance):
            diagnostics['page_boundary_overflow'] = [{'reason': 'measured glyph ink crosses the visible page boundary'}]
            raise UnsupportedLayout('measured glyph ink crosses the visible page boundary; revise the source or use preserve policy', diagnostics)
    diagnostics['unbounded_expansion_count'] = sum(
        1 for group in groups if 'container' not in group and
        group['x'] + safe_box_width(group, group['factor'], _dimensions, _quantized) / scale > group['right'] + .5)
    diagnostics['background_underlines'] = _underline_candidates(page, groups, scale)
    for group in groups:
        runs, factor = group['runs'], group['factor']
        width, ascent, descent, _, _ = _dimensions(runs, factor)
        box_width = safe_box_width(group, factor, _dimensions, _quantized)
        x, baseline = group['x'], group['baseline']
        rect = pymupdf.Rect(x, baseline - ascent / scale, x + box_width / scale, baseline + descent / scale)
        visible = rect * page.rotation_matrix
        cx, cy = (visible.x0 + visible.x1) / 2, (visible.y0 + visible.y1) / 2
        height = ascent + descent
        box = slide.shapes.add_textbox(Pt(ox + cx * scale - box_width / 2), Pt(oy + cy * scale - height / 2), Pt(box_width), Pt(height))
        box.rotation = page.rotation
        tf = box.text_frame
        tf.word_wrap = False
        tf.auto_size = MSO_AUTO_SIZE.NONE
        tf.vertical_anchor = MSO_ANCHOR.TOP
        tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
        p = tf.paragraphs[0]
        p.space_before = p.space_after = Pt(0)
        p.line_spacing = 1.0
        p.font.name = runs[0]['family']
        p.font.size = Emu(round(_quantized(runs[0], factor) * 12700))
        p.font.bold = runs[0]['bold']
        set_typefaces(p._p.get_or_add_pPr().get_or_add_defRPr(), runs[0]['family'])
        for item in runs:
            run = p.add_run()
            run.text = item['text']
            f = run.font
            f.name, f.bold, f.italic = item['family'], item['bold'], False
            f.underline = item['underline']
            size = _quantized(item, factor)
            f.size = Emu(round(size * 12700))
            c = item['color']
            f.color.rgb = RGBColor((c >> 16) & 255, (c >> 8) & 255, c & 255)
            apply_text_alpha(run, item.get('alpha', 255))
            props = run._r.get_or_add_rPr()
            set_typefaces(props, item['family'])
            if item['tracking']:
                props.set('spc', str(round(item['tracking'] * size / item['size'] * 100)))
            fonts.add(item['family'])
            faces.add((item['family'], item['bold']))
    return len(groups), diagnostics
