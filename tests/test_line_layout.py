"""Public, generated cross-document layout regressions. No private fixture."""
import io
import sys
import unittest
import zipfile
from pathlib import Path
from lxml import etree
import pymupdf
from pptx import Presentation

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
import convert
from fonts import face_for, measure
from text_layout import contiguous_lines, add_lines


def generated_pdf():
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=400)
    x = 30
    for text, font in [('Measure the ', 'helv'), ('orbital velocity', 'hebo'), (', then compare.', 'helv')]:
        page.insert_text((x, 60), text, fontname=font, fontsize=12)
        x += pymupdf.get_text_length(text, fontname=font, fontsize=12)
    page.insert_text((30, 110), 'Western column', fontsize=11)
    page.insert_text((330, 110), 'Eastern column', fontsize=11)
    page.draw_line((30, 112), (30 + pymupdf.get_text_length('Western column', fontsize=11), 112), width=0.6)
    for y, label, value in [(150, 'Sensor', '19.8'), (175, 'Sample', '31.4')]:
        page.insert_text((30, y), label, fontsize=10)
        page.insert_text((230, y), value, fontsize=10)
    metric = '7 of 13'
    right = 560
    page.insert_text((right - pymupdf.get_text_length(metric, fontsize=10), 150), metric, fontsize=10)
    page.insert_text((30, 225), 'A narrow independent line with punctuation.', fontsize=8)
    page.insert_text((30, 270), 'MONO LABEL', fontname='plex', fontfile=str(face_for('IBM Plex Mono')), fontsize=9)
    page = doc.new_page(width=460, height=350)
    page.insert_text((45, 80), 'Cropped rotated observatory', fontsize=15)
    page.set_cropbox(pymupdf.Rect(20, 20, 440, 330))
    page.set_rotation(90)
    return doc.tobytes()


class LineLayoutTests(unittest.TestCase):
    def test_generated_multidocument_layout(self):
        pdf = generated_pdf()
        data, report = convert.convert(pdf, font_policy='poppins', dpi=36)
        prs = Presentation(io.BytesIO(data))
        boxes = [s for s in prs.slides[0].shapes if s.has_text_frame]
        phrase = next(s for s in boxes if s.text == 'Measure the orbital velocity, then compare.')
        runs = phrase.text_frame.paragraphs[0].runs
        self.assertEqual(len(runs), 3)
        self.assertEqual([r.font.bold for r in runs], [False, True, False])
        self.assertEqual(len({r.font.size for r in runs}), 1)
        for text in ['Western column', 'Eastern column', 'Sensor', '19.8', 'Sample', '31.4', '7 of 13']:
            self.assertEqual(sum(s.text == text for s in boxes), 1)
        with pymupdf.open(stream=pdf, filetype='pdf') as source:
            for page, slide in zip(source, prs.slides):
                expected = ''.join(s['text'] for _, spans in convert._lines(page)[0] for s in spans)
                actual = ''.join(s.text for s in slide.shapes if s.has_text_frame)
                self.assertEqual(''.join(expected.split()), ''.join(actual.split()))
                for box in slide.shapes:
                    if not box.has_text_frame:
                        continue
                    self.assertGreater(box.width, 0)
                    self.assertGreater(box.height, 0)
                    self.assertEqual(box.rotation, page.rotation)
                    advance = 0
                    for run in box.text_frame.paragraphs[0].runs:
                        self.assertGreaterEqual(run.font.size.pt, 1)
                        width, _, _ = measure(face_for(run.font.name, bool(run.font.bold)), run.text, run.font.size.pt)
                        tracking = int(run._r.get_or_add_rPr().get('spc', '0')) / 100
                        advance += width + tracking * max(0, len(run.text) - 1)
                    self.assertLessEqual(advance * 1.04, box.width.pt + 0.03)
        self.assertFalse(any(d['overflow_count'] for d in report['layout_diagnostics']))
        self.assertFalse(any(d['collision_count'] for d in report['layout_diagnostics']))
        self.assertNotIn('background_underlines', report['layout_diagnostics'][0])
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            ns = {'a': 'http://schemas.openxmlformats.org/drawingml/2006/main'}
            theme = etree.fromstring(z.read('ppt/theme/theme1.xml'))
            for slot in ['majorFont', 'minorFont']:
                for script in ['latin', 'ea', 'cs']:
                    self.assertEqual(theme.find('.//a:' + slot + '/a:' + script, ns).get('typeface'), 'Poppins')

    def test_vector_card_bounds_and_short_label_renderer_safety(self):
        with pymupdf.open() as doc:
            page = doc.new_page(width=300, height=180)
            page.draw_rect(pymupdf.Rect(20, 20, 160, 145), color=(.5, .5, .5), fill=(1, 1, 1))
            page.insert_text((28, 50), 'Conservation and outdoor journeys', fontsize=7)
            page.insert_text((28, 90), 'Rare habitats and endangered species', fontsize=6.5)
            page.insert_text((270, 165), '09', fontname='plex', fontfile=str(face_for('IBM Plex Mono')), fontsize=6)
            data, _ = convert.convert(doc.tobytes(), dpi=36, font_policy='poppins')
        boxes = {s.text: s for s in Presentation(io.BytesIO(data)).slides[0].shapes if s.has_text_frame}
        for text in ['Conservation and outdoor journeys', 'Rare habitats and endangered species']:
            box = boxes[text]
            self.assertLessEqual(box.left.pt + box.width.pt, 153, text)
            advance = sum(measure(face_for(r.font.name, bool(r.font.bold)), r.text, r.font.size.pt)[0] for r in box.text_frame.paragraphs[0].runs)
            self.assertGreaterEqual(box.width.pt, advance * 1.08 + 1)
        number = boxes['09']
        self.assertGreaterEqual(number.width.pt, 2 * number.text_frame.paragraphs[0].runs[0].font.size.pt)
        self.assertLessEqual(number.left.pt + number.width.pt, 300)

    def test_reflow_only_into_verified_empty_card_slot(self):
        from reflow import reflow
        from text_layout import _runs, _dimensions, _quantized
        from line_fit import safe_box_width
        with pymupdf.open() as doc:
            page = doc.new_page(width=300, height=180)
            rect = pymupdf.Rect(20, 20, 170, 150)
            page.draw_rect(rect, fill=(1,1,1), color=None)
            sp = {'text': 'A long description that needs a natural break', 'origin': (28, 55),
                  'bbox': (28, 45, 155, 60), 'font': 'Helvetica', 'flags': 0, 'color': 0, 'size': 10}
            group = {'runs': _runs(page, [sp]), 'x': 28, 'right': 155, 'baseline': 55,
                     'container': rect, 'container_right': 162}
            groups = [group]
            reflow(groups, page, 1, _dimensions, safe_box_width)
            self.assertEqual(len(groups), 2)
            self.assertEqual(''.join(r['text'] for g in groups for r in g['runs']), sp['text'])
            self.assertGreater(groups[1]['baseline'], groups[0]['baseline'])
            self.assertGreaterEqual(min(_quantized(r, .8) for g in groups for r in g['runs']), 8)
            # A divider across the available slot forces fail-closed, no reflow.
            page.draw_line((25, 69), (165, 69), color=(0,0,0), width=1)
            groups = [group]
            reflow(groups, page, 1, _dimensions, safe_box_width)
            self.assertEqual(len(groups), 1)

    def test_poppins_ink_must_not_cross_visible_crop_edges(self):
        # Regression: PDF glyph ink at y=196 fits source, but Poppins's
        # descender extends past the 200pt slide. No silent clipped deck.
        with pymupdf.open() as doc:
            page = doc.new_page(width=200, height=200)
            page.insert_text((25, 196), 'gyp', fontsize=18)
            with self.assertRaisesRegex(convert.ConvertError, 'page boundary') as caught:
                convert.convert(doc.tobytes(), dpi=36, font_policy='poppins')
            self.assertNotIn('gyp', str(caught.exception))
            self.assertTrue(caught.exception.layout_diagnostics['page_boundary_overflow'])

    def test_tracking_does_not_falsely_move_first_glyph_past_edge(self):
        from line_fit import ink_rectangle
        from text_layout import _runs, _quantized
        with pymupdf.open() as doc:
            page = doc.new_page(width=200, height=200)
            sp = {'text': 'A B C D', 'origin': (10, 60), 'bbox': (10, 50, 37, 63),
                  'font': 'IBMPlexMono-Regular', 'flags': 8, 'color': 0, 'size': 10}
            runs = _runs(page, [sp])
            self.assertLess(runs[0]['tracking'], 0)
            rect = ink_rectangle({'runs': runs, 'x': 10, 'baseline': 60}, 1, 1, _quantized)
            self.assertGreaterEqual(rect[0], 10)

    def test_real_pdf_edge_descenders_with_rotation_and_crop(self):
        for rotation in (0, 90, 180, 270):
            with self.subTest(rotation=rotation), pymupdf.open() as doc:
                page = doc.new_page(width=240, height=220)
                page.set_cropbox(pymupdf.Rect(10, 10, 210, 210))
                page.insert_text((25, 196), 'gyp', fontsize=18)
                page.set_rotation(rotation)
                with self.assertRaisesRegex(convert.ConvertError, 'page boundary'):
                    convert.convert(doc.tobytes(), dpi=36, font_policy='poppins')

    def test_all_four_edges_with_rotation_and_crop(self):
        from pptx import Presentation
        def run(x, y, text, rotation=0, crop=False, font='Helvetica', scale=1):
            with pymupdf.open() as doc:
                page = doc.new_page(width=240, height=220)
                if crop:
                    page.set_cropbox(pymupdf.Rect(10, 10, 210, 210))
                page.set_rotation(rotation)
                sp = {'text': text, 'origin': (x, y), 'bbox': (x, y-10, x+10, y+3),
                      'font': font, 'flags': 0, 'color': 0, 'size': 18}
                prs = Presentation()
                slide = prs.slides.add_slide(prs.slide_layouts[6])
                return add_lines(slide, page, [(pymupdf.Rect(sp['bbox']), [sp])], scale, 7, 13, set(), set())
        for rotation in (0, 90, 180, 270):
            for crop in (False, True):
                width, height = (200, 200) if crop else (240, 220)
                for x, y, text in [(20, height-1, 'gyp'), (20, 2, 'H'), (-4, 100, 'H'), (width-1, 100, 'Heading words')]:
                    with self.subTest(rotation=rotation, crop=crop, x=x, y=y), self.assertRaisesRegex(ValueError, 'page (boundary|edge)'):
                        run(x, y, text, rotation, crop)
        for font in ('Helvetica', 'IBMPlexMono-Regular'):
            with self.subTest(font=font), self.assertRaisesRegex(ValueError, 'page boundary'):
                run(20, 219, 'gyp', font=font)
        with self.assertRaisesRegex(ValueError, 'page boundary'):
            run(20, 1, '→')  # symbol fallback metrics
        for scale in (.5, 2):
            with self.assertRaisesRegex(ValueError, 'page boundary'):
                run(20, 219, 'gyp', rotation=90, scale=scale)
            self.assertEqual(run(20, 100, 'safe', rotation=90, scale=scale)[0], 1)

    def test_geometry_splits_columns_but_not_inline_styles(self):
        def span(text, x, end, bold=False):
            return {'text': text, 'origin': (x, 50), 'bbox': (x, 40, end, 53), 'size': 10,
                    'font': 'Helvetica-Bold' if bold else 'Helvetica', 'flags': 16 if bold else 0, 'color': 0}
        spans = [span('alpha ', 20, 45), span('beta', 45.01, 65, True), span('.', 65.01, 67), span('independent', 220, 270)]
        groups = contiguous_lines([(pymupdf.Rect(20, 40, 270, 53), spans)])
        self.assertEqual([''.join(s['text'] for s in g) for g in groups], ['alpha beta.', 'independent'])

    def test_unrelated_headings_are_not_globally_coupled(self):
        def output(include_remote):
            with pymupdf.open() as doc:
                page = doc.new_page(width=400, height=300)
                page.insert_text((30, 50), 'Observatory heading', fontsize=20)
                if include_remote:
                    page.insert_text((30, 150), '#', fontsize=20)
                data, _ = convert.convert(doc.tobytes(), font_policy='poppins', dpi=36)
            prs = Presentation(io.BytesIO(data))
            return next(s for s in prs.slides[0].shapes if s.has_text_frame and s.text == 'Observatory heading').text_frame.paragraphs[0].runs[0].font.size.pt
        self.assertEqual(output(False), output(True))

    def test_uniform_heading_size_only_for_nearby_same_block(self):
        with pymupdf.open() as doc:
            page = doc.new_page(width=600, height=300)
            prs = Presentation()
            slide = prs.slides.add_slide(prs.slide_layouts[6])
            def sp(text, x, y, block):
                return {'text': text, 'origin': (x, y), 'bbox': (x, y-18, x+80, y+4),
                        'font': 'Helvetica', 'flags': 0, 'color': 0, 'size': 20, '_block_id': block}
            spans = [sp('Parallel ideas', 20, 40, 1), sp('descend nearby', 20, 60, 1),
                     sp('Remote', 320, 40, 2)]
            lines = [(pymupdf.Rect(s['bbox']), [s]) for s in spans]
            add_lines(slide, page, lines, 1, 0, 0, set(), set())
            sizes = {shape.text: shape.text_frame.paragraphs[0].runs[0].font.size.pt for shape in slide.shapes}
            self.assertEqual(sizes['Parallel ideas'], sizes['descend nearby'])
            self.assertEqual(sizes['Remote'], 20)

    def test_tiny_cell_must_not_expand_through_same_baseline_neighbor(self):
        with pymupdf.open() as doc:
            page = doc.new_page(width=200, height=200)
            prs = Presentation()
            slide = prs.slides.add_slide(prs.slide_layouts[6])
            def sp(text, x, right):
                return {'text': text, 'origin': (x, 50), 'bbox': (x, 40, right, 53),
                        'font': 'Helvetica', 'flags': 0, 'color': 0, 'size': 10}
            a, b = sp('Unrelated impossible phrase', 20, 20.01), sp('Neighbor', 25, 80)
            with self.assertRaisesRegex(ValueError, 'unsupported layout') as caught:
                add_lines(slide, page, [(pymupdf.Rect(a['bbox']), [a]), (pymupdf.Rect(b['bbox']), [b])], 1, 0, 0, set(), set())
            self.assertTrue(caught.exception.layout_diagnostics['minimum_size_overflow'])
            self.assertEqual(len(slide.shapes), 0, 'unsafe layout must fail before emitting boxes')

    def test_short_numeric_labels_use_free_cell_not_pdf_ink_box(self):
        with pymupdf.open() as doc:
            page = doc.new_page(width=240, height=140)
            page.insert_text((20, 40), '#', fontsize=5.0625)
            page.insert_text((60, 40), '72', fontsize=5.9025)
            page.insert_text((100, 40), 'Value', fontsize=8)
            data, _ = convert.convert(doc.tobytes(), font_policy='poppins', dpi=36)
        prs = Presentation(io.BytesIO(data))
        sizes = {s.text: s.text_frame.paragraphs[0].runs[0].font.size.pt for s in prs.slides[0].shapes if s.has_text_frame}
        self.assertGreaterEqual(sizes['#'] / 5.0625, 0.99)
        self.assertGreaterEqual(sizes['72'] / 5.9025, 0.99)

    def test_mixed_unicode_cluster_fallback_preserves_text(self):
        from text_layout import _runs
        with pymupdf.open() as doc:
            page = doc.new_page()
            source = {'text': 'Map → City', 'origin': (20, 50), 'bbox': (20, 40, 100, 53),
                      'font': 'Helvetica', 'flags': 0, 'color': 0, 'size': 10}
            runs = _runs(page, [source])
            self.assertEqual(''.join(r['text'] for r in runs), source['text'])
            self.assertTrue(any(r['family'] == 'Noto Sans Symbols' and r['text'] == '→' for r in runs))
            self.assertTrue(any(r['family'] == 'Poppins' for r in runs))
            combining = _runs(page, [dict(source, text='a\u0301 → City')])
            self.assertEqual(''.join(r['text'] for r in combining), 'a\u0301 → City')
            self.assertTrue(any('a\u0301' in r['text'] for r in combining))
            with self.assertRaises(ValueError):
                _runs(page, [dict(source, text='Map \U0010ffff City')])
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((20, 70), 'Map → City', fontname='symbol_source', fontfile=str(face_for('Noto Sans Symbols')), fontsize=12)
            data, _ = convert.convert(doc.tobytes(), dpi=36, font_policy='poppins')
        box = next(s for s in Presentation(io.BytesIO(data)).slides[0].shapes if s.has_text_frame)
        self.assertEqual(box.text, 'Map → City')
        self.assertEqual([r.font.name for r in box.text_frame.paragraphs[0].runs], ['Poppins', 'Noto Sans Symbols', 'Poppins'])

    def test_severe_shrink_refuses_even_if_one_pt_could_fit(self):
        with pymupdf.open() as doc:
            page = doc.new_page(width=200, height=100)
            prs = Presentation()
            slide = prs.slides.add_slide(prs.slide_layouts[6])
            def sp(text, x, right):
                return {'text': text, 'origin': (x, 50), 'bbox': (x, 40, right, 53),
                        'font': 'Helvetica', 'flags': 0, 'color': 0, 'size': 10}
            a, b = sp('Long enough phrase', 20, 24), sp('Neighbor', 40, 80)
            with self.assertRaisesRegex(ValueError, 'readability limit') as caught:
                add_lines(slide, page, [(pymupdf.Rect(a['bbox']), [a]), (pymupdf.Rect(b['bbox']), [b])], 1, 0, 0, set(), set())
            self.assertTrue(caught.exception.layout_diagnostics['severe_shrink'])
            self.assertEqual(len(slide.shapes), 0)

    def test_generated_narrow_pdf_reports_minimum_font_fallback(self):
        with pymupdf.open() as doc:
            page = doc.new_page(width=240, height=140)
            text = 'Tiny geological laboratory annotations must remain fully extractable.'
            page.insert_text((20, 40), text, fontsize=0.4)
            data, report = convert.convert(doc.tobytes(), dpi=36, font_policy='poppins')
        prs = Presentation(io.BytesIO(data))
        box = next(s for s in prs.slides[0].shapes if s.has_text_frame)
        self.assertEqual(box.text, text)
        self.assertEqual(box.text_frame.paragraphs[0].runs[0].font.size.pt, 1)
        self.assertFalse(report['layout_diagnostics'][0]['overflow_count'])  # safe free space available

    def test_minimum_size_fallback_and_tracking(self):
        with pymupdf.open() as doc:
            page = doc.new_page(width=200, height=200)
            prs = Presentation()
            slide = prs.slides.add_slide(prs.slide_layouts[6])
            tiny = {'text': 'Unrelated impossibly narrow phrase', 'origin': (20, 50), 'bbox': (20, 40, 20.01, 53),
                    'font': 'Helvetica', 'flags': 0, 'color': 0, 'size': 10}
            count, report = add_lines(slide, page, [(pymupdf.Rect(tiny['bbox']), [tiny])], 1, 0, 0, set(), set())
            self.assertEqual(count, 1)
            self.assertFalse(report['minimum_size_overflow'])
            self.assertGreater(slide.shapes[0].text_frame.paragraphs[0].runs[0].font.size.pt, 8)
            natural = measure(face_for('IBM Plex Mono'), 'TRACKED', 9)[0]
            mono = dict(tiny, text='TRACKED', font='IBMPlexMono-Regular', flags=8, size=9,
                        origin=(20, 100), bbox=(20, 90, 20 + natural + 6, 103))
            add_lines(slide, page, [(pymupdf.Rect(mono['bbox']), [mono])], 1, 0, 0, set(), set())
            run = slide.shapes[1].text_frame.paragraphs[0].runs[0]
            self.assertEqual(run.text, 'TRACKED')
            self.assertGreater(int(run._r.get_or_add_rPr().get('spc')), 0)

    def test_word_gap_spaces_preserved_and_negative_tracking_clamped(self):
        with pymupdf.open() as doc:
            page = doc.new_page(width=400, height=160)
            size = 12.0
            x = 20.0
            mono_font = pymupdf.Font(fontfile=str(face_for('IBM Plex Mono')))
            for word in ('AI', 'DISCOVERY', 'AUDIT', '·', '3', 'TOPICS'):
                page.insert_text((x, 50), word, fontname='plex', fontfile=str(face_for('IBM Plex Mono')), fontsize=size)
                x += mono_font.text_length(word, fontsize=size) + size * 0.30
            # Style-transition within one word (< 0.10 * size gap) must not add a space.
            page.insert_text((20, 90), 'foo', fontname='helv', fontsize=12)
            foo_w = pymupdf.get_text_length('foo', fontname='helv', fontsize=12)
            page.insert_text((20 + foo_w + 0.4, 90), 'bar', fontname='hebo', fontsize=12)
            data, report = convert.convert(doc.tobytes(), dpi=36, font_policy='poppins')
        self.assertFalse(any(d['overflow_count'] for d in report['layout_diagnostics']))
        boxes = [s for s in Presentation(io.BytesIO(data)).slides[0].shapes if s.has_text_frame]
        texts = [b.text for b in boxes]
        self.assertIn('AI DISCOVERY AUDIT · 3 TOPICS', texts)
        self.assertIn('foobar', texts)
        # Negative IBM Plex Mono tracking is clamped to >= -0.05 * size.
        with pymupdf.open() as doc:
            page = doc.new_page(width=200, height=100)
            prs = Presentation()
            slide = prs.slides.add_slide(prs.slide_layouts[6])
            mono = {'text': 'AI DISCOVERY', 'origin': (20, 50), 'bbox': (20, 40, 25, 53),
                    'font': 'IBMPlexMono-Regular', 'flags': 8, 'color': 0, 'size': 10}
            add_lines(slide, page, [(pymupdf.Rect(mono['bbox']), [mono])], 1, 0, 0, set(), set())
            run = slide.shapes[0].text_frame.paragraphs[0].runs[0]
            spc = int(run._r.get_or_add_rPr().get('spc', '0'))
            self.assertGreaterEqual(spc, -50)

    def test_text_alpha_preserved_for_semitransparent_runs(self):
        ns = {'a': 'http://schemas.openxmlformats.org/drawingml/2006/main'}
        with pymupdf.open() as doc:
            page = doc.new_page(width=300, height=120)
            page.insert_text((20, 40), 'Muted secondary text', fontsize=12, color=(0.2, 0.2, 0.2), fill_opacity=0.5)
            page.insert_text((20, 80), 'Opaque primary text', fontsize=12, color=(0.2, 0.2, 0.2))
            pdf = doc.tobytes()
        for policy in ('poppins', 'preserve'):
            with self.subTest(policy=policy):
                data, _ = convert.convert(pdf, dpi=36, font_policy=policy)
                boxes = {s.text: s for s in Presentation(io.BytesIO(data)).slides[0].shapes if s.has_text_frame}
                muted_run = boxes['Muted secondary text'].text_frame.paragraphs[0].runs[0]
                opaque_run = boxes['Opaque primary text'].text_frame.paragraphs[0].runs[0]
                alpha_node = muted_run._r.find('a:rPr/a:solidFill/a:srgbClr/a:alpha', ns)
                self.assertIsNotNone(alpha_node)
                self.assertAlmostEqual(int(alpha_node.get('val')) / 100000, 0.5, delta=0.02)
                self.assertIsNone(opaque_run._r.find('a:rPr/a:solidFill/a:srgbClr/a:alpha', ns))

    def test_wide_letter_spacing_does_not_synthesize_inter_letter_spaces(self):
        mono_path = str(face_for('IBM Plex Mono'))
        mono_font = pymupdf.Font(fontfile=mono_path)
        label = 'AI DISCOVERY AUDIT · DOMESTIC HOLIDAYS · AUSTRALIA'
        for ls in (0.16, 0.20):
            with self.subTest(letter_spacing=ls), pymupdf.open() as doc:
                page = doc.new_page(width=700, height=200)
                size = 7.31
                x = 40.0
                for ch in label:
                    page.insert_text((x, 50), ch, fontname='plex', fontfile=mono_path, fontsize=size)
                    x += size * (0.60 + ls)
                x = 40.0
                for ch in 'SUMMARY':
                    page.insert_text((x, 90), ch, fontname='plex', fontfile=mono_path, fontsize=size)
                    x += size * (0.60 + ls)
                x = 40.0
                for word in ('Hello', 'World'):
                    page.insert_text((x, 130), word, fontname='plex', fontfile=mono_path, fontsize=10.0)
                    x += mono_font.text_length(word, fontsize=10.0) + 10.0 * 0.28
                data, _ = convert.convert(doc.tobytes(), dpi=36, font_policy='poppins')
                boxes = [s for s in Presentation(io.BytesIO(data)).slides[0].shapes if s.has_text_frame]
                texts = [b.text for b in boxes]
                self.assertIn(label, texts)
                self.assertIn('SUMMARY', texts)
                self.assertIn('Hello World', texts)
                label_box = next(b for b in boxes if b.text == label)
                run = label_box.text_frame.paragraphs[0].runs[0]
                spc = int(run._r.get_or_add_rPr().get('spc', '0'))
                self.assertGreater(spc, 50)

    def test_inter_span_gap_before_bold_phrase_not_split(self):
        with pymupdf.open() as doc:
            page = doc.new_page(width=500, height=120)
            size = 18.0
            page.insert_text((100, 50), '×', fontname='helv', fontsize=size)
            w = pymupdf.get_text_length('×', fontname='helv', fontsize=size)
            page.insert_text((100 + w + size * 0.55, 50), 'Tourism and Events NT', fontname='hebo', fontsize=size)
            data, _ = convert.convert(doc.tobytes(), dpi=36, font_policy='poppins')
        boxes = [s for s in Presentation(io.BytesIO(data)).slides[0].shapes if s.has_text_frame]
        self.assertTrue(any('Tourism and Events NT' in b.text and '×' in b.text for b in boxes))

if __name__ == '__main__':
    unittest.main()
