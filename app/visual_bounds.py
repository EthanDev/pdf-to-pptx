"""Conservative detection of closed filled visual containers, not redesign."""
import pymupdf


def assign_containers(page, groups):
    """Find smallest contrasting closed background enclosing source text.

    A shape is a candidate only when its path consists of rects or closed
    lines/curves with a fill; shadows of the same color as text are excluded.
    Text staying within a shape is not proof of its semantics. Complex clipping,
    images and nested artwork remain visual-review limitations.
    """
    page_area = page.cropbox.width * page.cropbox.height
    shapes = []
    for drawing in page.get_drawings():
        if 'f' not in drawing['type'] or drawing.get('fill') is None or drawing.get('fill_opacity', 1) < .9:
            continue
        rect = pymupdf.Rect(drawing['rect'])
        if rect.width < 30 or rect.height < 20 or rect.width * rect.height >= page_area * .85:
            continue
        items = drawing['items']
        if len(items) == 1 and items[0][0] == 're':
            pass
        elif items and all(item[0] in ('l', 'c') for item in items):
            # A filled path is implicitly closed; reject disconnected/multi-path.
            start, prev = items[0][1], items[-1][-1]
            if any(abs(items[i][1].x - items[i-1][-1].x) > .2 or abs(items[i][1].y - items[i-1][-1].y) > .2 for i in range(1,len(items))):
                continue
            if abs(start.x - prev.x) > .2 or abs(start.y - prev.y) > .2:
                continue
        else:
            continue
        shapes.append((rect, drawing['fill']))
    for group in groups:
        color = group['runs'][0]['color']
        rgb = tuple(((color >> shift) & 255) / 255 for shift in (16, 8, 0))
        options = []
        for rect, fill in shapes:
            if sum(abs(a-b) for a,b in zip(rgb, fill)) < .3:
                continue
            if rect.x0 <= group['x'] <= group['right'] <= rect.x1 + .5 and rect.y0 < group['baseline'] < rect.y1:
                options.append(rect)
        if options:
            group['container'] = min(options, key=lambda r: r.width * r.height)
    # Infer shared left padding from source text inside each candidate. A
    # right-aligned numeric field must not use its huge left offset as padding.
    for group in groups:
        rect = group.get('container')
        if rect is None:
            continue
        insets = [g['x'] - rect.x0 for g in groups if g.get('container') == rect and 0 <= g['x']-rect.x0 <= rect.width * .2]
        inset = min(insets, default=min(4.0, rect.width * .05))
        group['container_right'] = rect.x1 - max(1, inset)
