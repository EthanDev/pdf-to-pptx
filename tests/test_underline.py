"""Generated underline safety tests, no external fixture."""
import io
import os
import sys
import unittest
from pathlib import Path
import pymupdf
from pptx import Presentation
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
import convert
PRIVATE = os.environ.get('PDF_TO_PPTX_PRIVATE_FIXTURE')


def source_pdf(*, kind='full', rotation=0):
    doc = pymupdf.open()
    p = doc.new_page(width=400, height=240)
    p.draw_rect(p.rect, color=None, fill=(.3, .7, .4))
    pieces = [('The ', 'helv'), ('bold', 'hebo'), (' phrase', 'helv')]
    x = 40
    for text, font in pieces:
        p.insert_text((x, 80), text, fontname=font, fontsize=16, color=(0, .1, 0))
        x += pymupdf.get_text_length(text, fontname=font, fontsize=16)
    start = 40 if kind != 'partial' else 40 + pymupdf.get_text_length('The ', fontsize=16)
    if kind == 'divider':
        start, x = 25, 320
    if kind == 'stroke':
        p.draw_line((start, 83.6), (x, 83.6), color=(0, .1, 0), width=1.2)
    else:
        p.draw_rect(pymupdf.Rect(start, 83, x, 84.2), color=None, fill=(0, .1, 0))
    if kind == 'intersect':
        p.draw_rect(pymupdf.Rect(start + 4, 82.5, start + 6, 85), color=None, fill=(1, 0, 0))
    p.insert_text((40, 130), 'Separate annotation', fontsize=10)
    p.draw_rect(pymupdf.Rect(260, 150, 300, 180), color=None, fill=(1, 0, 0))
    if rotation:
        p.set_rotation(rotation)
    return doc.tobytes()


class UnderlineTests(unittest.TestCase):
    def test_generated_full_and_partial_native_underlines(self):
        for kind, expected in [('full', 'The bold phrase'), ('partial', 'bold phrase'), ('stroke', 'The bold phrase')]:
            with self.subTest(kind=kind):
                pdf = source_pdf(kind=kind)
                out, report = convert.convert(pdf, dpi=72, font_policy='poppins')
                slide = Presentation(io.BytesIO(out)).slides[0]
                box = next(s for s in slide.shapes if s.has_text_frame and s.text == 'The bold phrase')
                runs = box.text_frame.paragraphs[0].runs
                self.assertEqual(''.join(r.text for r in runs if r.font.underline), expected)
                self.assertEqual(''.join(r.text for r in runs), 'The bold phrase')
                self.assertTrue(any(r.font.bold for r in runs))
                self.assertTrue(report['layout_diagnostics'][0]['underline_repair']['repaired'])

    def test_rejects_dividers_intersections_and_rotation(self):
        for kind, rotation in [('divider', 0), ('intersect', 0), ('full', 90)]:
            with self.subTest(kind=kind, rotation=rotation):
                out, report = convert.convert(source_pdf(kind=kind, rotation=rotation), dpi=72, font_policy='poppins')
                box = next(s for s in Presentation(io.BytesIO(out)).slides[0].shapes if s.has_text_frame and s.text == 'The bold phrase')
                self.assertFalse(any(r.font.underline for r in box.text_frame.paragraphs[0].runs))
                self.assertFalse(report['layout_diagnostics'][0]['underline_repair']['repaired'])

    @unittest.skipUnless(PRIVATE and Path(PRIVATE).is_file(), 'set PDF_TO_PPTX_PRIVATE_FIXTURE to a local PDF')
    def test_private_fixture_underline_pixel_isolation(self):
        from underline import find_underlines, erase_underlines
        pdf = Path(PRIVATE).read_bytes()
        with pymupdf.open(stream=pdf, filetype='pdf') as doc:
            found = None
            for page in doc:
                candidates, _ = find_underlines(page, convert._lines(page)[0])
                if candidates:
                    found = (page, candidates)
                    break
            if found is None:
                self.skipTest('fixture has no confidently matched underlines')
            page, candidates = found
            page_index = page.number
            expected = [''.join(s['text'] for s in c['spans'])[c['start']:c['end']] for c in candidates]
            before = page.get_pixmap(alpha=False, dpi=144)
            original_text = page.get_text()
            erase_underlines(page, candidates)
            after = page.get_pixmap(alpha=False, dpi=144)
            self.assertTrue(page.get_text() == original_text, 'source extraction changed')
            self.assertIsNone(page.first_annot)
            from PIL import Image, ImageChops, ImageDraw
            a = Image.frombytes('RGB', (before.width, before.height), before.samples)
            b = Image.frombytes('RGB', (after.width, after.height), after.samples)
            diff = ImageChops.difference(a, b).convert('L')
            mask = Image.new('L', a.size, 255)
            draw = ImageDraw.Draw(mask)
            for candidate in candidates:
                r = candidate['rect']
                draw.rectangle((int(r.x0*2)-2, int(r.y0*2)-2, int(r.x1*2)+2, int(r.y1*2)+2), fill=0)
            self.assertIsNone(ImageChops.multiply(diff, mask).getbbox())
            self.assertIsNotNone(diff.getbbox())
        data, rep = convert.convert(pdf, dpi=36, font_policy='poppins')
        self.assertEqual(rep['layout_diagnostics'][page_index]['underline_repair']['repaired'], len(candidates))
        slide = Presentation(io.BytesIO(data)).slides[page_index]
        actual = [''.join(r.text for r in s.text_frame.paragraphs[0].runs if r.font.underline) for s in slide.shapes if s.has_text_frame]
        for text in expected:
            self.assertTrue(any(text in part for part in actual), 'underlined source range missing')

    def test_conversion_refuses_unapplied_redact_annotation(self):
        with pymupdf.open(stream=source_pdf(), filetype='pdf') as doc:
            page = doc[0]
            page.add_redact_annot(pymupdf.Rect(260, 150, 300, 180), fill=(1,1,1))
            pdf = doc.tobytes()
        with self.assertRaisesRegex(convert.ConvertError, '[Rr]edaction annotation'):
            convert.convert(pdf, font_policy='poppins', dpi=36)
        with self.assertRaisesRegex(convert.ConvertError, '[Rr]edaction annotation'):
            convert.convert(pdf, font_policy='preserve', dpi=36)

    def test_existing_annotations_leave_page_unchanged(self):
        from underline import find_underlines
        with pymupdf.open(stream=source_pdf(), filetype='pdf') as doc:
            page = doc[0]
            page.add_text_annot((310, 30), 'Note')
            before = page.get_pixmap(alpha=False).samples
            candidates, report = find_underlines(page, convert._lines(page)[0])
            self.assertFalse(candidates)
            self.assertIn('existing_annotations', report['reason_counts'])
            self.assertEqual(before, page.get_pixmap(alpha=False).samples)
            self.assertIsNotNone(page.first_annot)

    def test_stroke_removal_and_cropped_page_rejection(self):
        from underline import find_underlines, erase_underlines
        with pymupdf.open(stream=source_pdf(kind='stroke'), filetype='pdf') as doc:
            page = doc[0]
            candidates, _ = find_underlines(page, convert._lines(page)[0])
            self.assertEqual(len(candidates), 1)
            erase_underlines(page, candidates)
            self.assertFalse(any(d['type'] == 's' for d in page.get_drawings()))
            self.assertIsNone(page.first_annot)
        with pymupdf.open(stream=source_pdf(), filetype='pdf') as doc:
            page = doc[0]
            page.set_cropbox(pymupdf.Rect(10, 10, 390, 230))
            candidates, report = find_underlines(page, convert._lines(page)[0])
            self.assertFalse(candidates)
            self.assertIn('rotated_or_cropped_page', report['reason_counts'])

    def test_redaction_changes_only_underline_region(self):
        from underline import find_underlines, erase_underlines
        with pymupdf.open(stream=source_pdf(), filetype='pdf') as doc:
            page = doc[0]
            candidates, diag = find_underlines(page, convert._lines(page)[0])
            self.assertEqual(len(candidates), 1)
            before = page.get_pixmap(alpha=False, dpi=144)
            erase_underlines(page, candidates)
            after = page.get_pixmap(alpha=False, dpi=144)
            self.assertIsNone(page.first_annot)
            self.assertIn('The bold phrase', page.get_text())
            from PIL import Image, ImageChops
            a = Image.frombytes('RGB', (before.width, before.height), before.samples)
            b = Image.frombytes('RGB', (after.width, after.height), after.samples)
            bbox = ImageChops.difference(a, b).getbbox()
            self.assertIsNotNone(bbox)
            r = candidates[0]['rect']
            self.assertGreaterEqual(bbox[0], int(r.x0 * 2) - 2)
            self.assertLessEqual(bbox[2], int(r.x1 * 2) + 2)
            self.assertGreaterEqual(bbox[1], int(r.y0 * 2) - 2)
            self.assertLessEqual(bbox[3], int(r.y1 * 2) + 2)

if __name__ == '__main__': unittest.main()
