"""Worker font-policy and privacy boundary tests."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import pymupdf
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
import convert_worker, convert

LIMITS = {'max_pages': 200, 'max_page_pt': 4000, 'max_page_pixels': 2000000, 'max_pptx_mb': 300}
SECRET = 'PRIVATE-URL-https://secret.invalid/client-data'

class WorkerPolicy(unittest.TestCase):
    def test_policy_explicit_preserve_and_poppins(self):
        with tempfile.TemporaryDirectory() as folder:
            with pymupdf.open() as doc:
                page = doc.new_page()
                page.insert_text((30, 60), 'ordinary test')
                Path(folder, 'in.pdf').write_bytes(doc.tobytes())
            with patch.dict(os.environ, {'PDF_TO_PPTX_FONT_POLICY': 'poppins'}):
                convert_worker.run(folder, LIMITS)
                result = json.loads(Path(folder, 'result.json').read_text())
                self.assertEqual(result['report']['fonts'], ['Helvetica'])
            convert_worker.run(folder, LIMITS, font_policy='poppins')
            result = json.loads(Path(folder, 'result.json').read_text())
            self.assertEqual(result['report']['font_policy'], 'poppins')
            convert_worker.run(folder, LIMITS, font_policy='unknown')
            result = json.loads(Path(folder, 'result.json').read_text())
            self.assertFalse(result['ok'])
            self.assertIn('font policy', result['error'].lower())

    def test_bounded_success_summary_with_no_source_text(self):
        with tempfile.TemporaryDirectory() as folder:
            with pymupdf.open() as doc:
                for _ in range(4):
                    page = doc.new_page(width=500, height=700)
                    for i in range(40):
                        page.insert_text((20, 30 + i * 16), SECRET, fontsize=7)
                Path(folder, 'in.pdf').write_bytes(doc.tobytes())
            convert_worker.run(folder, LIMITS, font_policy='poppins')
            raw = Path(folder, 'result.json').read_text()
            self.assertNotIn(SECRET, raw)
            self.assertLess(len(raw), 25000)
            result = json.loads(raw)
            self.assertTrue(result['ok'], result)
            self.assertEqual(result['report']['pages'], 4)
            self.assertIn('layout_diagnostics', result['report'])

    def test_direct_converter_report_redacts_text_and_font_names(self):
        with pymupdf.open() as doc:
            doc.new_page().insert_text((20, 40), SECRET)
            pdf = doc.tobytes()
        _, report = convert.convert(pdf, font_policy='poppins', dpi=36)
        self.assertNotIn(SECRET, json.dumps(report))
        self.assertNotIn('line_fits', json.dumps(report))
        hostile = convert_worker._safe_report({'pages': 1, 'fonts': [SECRET], 'warnings': [SECRET], 'extra': SECRET,
            'layout_diagnostics': [{'page': 1, 'line_fits': [{'text': SECRET}], 'underline_repair': {'repaired': 0, 'ambiguous': 1, 'reason_counts': {SECRET: 1}}}]})
        self.assertNotIn(SECRET, json.dumps(hostile))
        self.assertNotIn('extra', hostile)

    def test_worst_case_diagnostics_bounded(self):
        page = {'page': 1, 'line_fits': [{'text': SECRET}] * 5000,
                'severe_shrink': [{'text': SECRET}], 'background_underlines': [{'text': SECRET}],
                'underline_repair': {'repaired': 3, 'ambiguous': 1, 'reason_counts': {'nontrivial_clip': 1}}}
        report = convert_worker._safe_report({'pages': 200, 'warnings': [], 'layout_diagnostics': [dict(page, page=i) for i in range(1, 201)]})
        raw = json.dumps(report)
        self.assertNotIn(SECRET, raw)
        self.assertLess(len(raw.encode()), 256000)
        self.assertEqual(len(report['layout_diagnostics']), 200)

    def test_page_boundary_failure_actionable_without_text(self):
        with tempfile.TemporaryDirectory() as folder:
            with pymupdf.open() as doc:
                doc.new_page(width=200, height=200).insert_text((25, 196), 'gyp', fontsize=18)
                Path(folder, 'in.pdf').write_bytes(doc.tobytes())
            convert_worker.run(folder, LIMITS, font_policy='poppins')
            result = json.loads(Path(folder, 'result.json').read_text())
            self.assertFalse(result['ok'])
            self.assertIn('page 1', result['error'])
            self.assertIn('page boundary', result['error'])
            self.assertNotIn('gyp', result['error'])
            self.assertFalse(Path(folder, 'out.pptx').exists())

    def test_direct_unsafe_layout_error_does_not_expose_source_text(self):
        from text_layout import add_lines
        from pptx import Presentation
        with pymupdf.open() as doc:
            page = doc.new_page(width=200, height=150)
            prs = Presentation()
            slide = prs.slides.add_slide(prs.slide_layouts[6])
            def sp(text, x, end):
                return {'text': text, 'font': 'Helvetica', 'flags': 0, 'color': 0, 'size': 10,
                        'origin': (x, 50), 'bbox': (x, 40, end, 55)}
            a, b = sp(SECRET, 20, 21), sp('other', 25, 40)
            with self.assertRaises(ValueError) as caught:
                add_lines(slide, page, [(pymupdf.Rect(a['bbox']), [a]), (pymupdf.Rect(b['bbox']), [b])], 1, 0, 0, set(), set())
            self.assertNotIn(SECRET, str(caught.exception))
            self.assertNotIn(SECRET, json.dumps(caught.exception.layout_diagnostics))

    def test_sanitized_actionable_layout_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, 'in.pdf').write_bytes(b'irrelevant')
            exc = convert.ConvertError('Poppins font policy, page 7: unsupported layout: ' + SECRET)
            exc.layout_diagnostics = {'severe_shrink': [{'text': SECRET}]}
            with patch.object(convert, 'convert', side_effect=exc):
                convert_worker.run(folder, LIMITS, font_policy='poppins')
            raw = Path(folder, 'result.json').read_text()
            self.assertNotIn(SECRET, raw)
            self.assertIn('page 7', raw.lower())
            self.assertIn('70%', raw)
            self.assertLess(len(raw), 2000)

if __name__ == '__main__': unittest.main()
