"""Bundled-font tests. Optional local PDF is never stored in this repository."""
import io
import json
import os
import sys
import unittest
import zipfile
from pathlib import Path
from lxml import etree
from pptx import Presentation
import pymupdf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
import convert
from fonts import face_for, measure

PRIVATE = os.environ.get('PDF_TO_PPTX_PRIVATE_FIXTURE')


class FontTests(unittest.TestCase):
    @unittest.skipUnless(PRIVATE and Path(PRIVATE).is_file(), 'set PDF_TO_PPTX_PRIVATE_FIXTURE to a local PDF')
    def test_private_pdf_preserves_text_metrics_and_embedded_fonts(self):
        pdf = Path(PRIVATE).read_bytes()
        data, report = convert.convert(pdf, dpi=36, font_policy='poppins')
        prs = Presentation(io.BytesIO(data))
        ns = {'a': 'http://schemas.openxmlformats.org/drawingml/2006/main'}
        with pymupdf.open(stream=pdf, filetype='pdf') as source:
            self.assertEqual(len(prs.slides), len(source))
            for page_index, (page, slide) in enumerate(zip(source, prs.slides), 1):
                lines, _ = convert._lines(page)
                expected = ''.join(sp['text'] for _, spans in lines for sp in spans)
                boxes = [s for s in slide.shapes if s.has_text_frame]
                actual = ''.join(s.text for s in boxes)
                self.assertTrue(expected == actual, f'page {page_index}: extracted text or whitespace differs')
                for box in boxes:
                    advance = 0
                    p = box.text_frame.paragraphs[0]
                    for run in p.runs:
                        self.assertGreaterEqual(run.font.size.pt, 1)
                        width, _, _ = measure(face_for(run.font.name, bool(run.font.bold)), run.text, run.font.size.pt)
                        tracking = int(run._r.get_or_add_rPr().get('spc', '0')) / 100
                        advance += width + tracking * max(0, len(run.text) - 1)
                        for script in ('latin', 'ea', 'cs'):
                            self.assertEqual(run._r.find('a:rPr/a:' + script, ns).get('typeface'), run.font.name)
                    self.assertLessEqual(advance * 1.04, box.width.pt + .03)
                    self.assertIsNotNone(p._p.find('a:pPr/a:defRPr/a:latin', ns))
                if len(expected.strip()) > 30:
                    self.assertTrue(expected.strip()[:30] not in json.dumps(report), f'page {page_index}: report contains source text')
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            root = etree.fromstring(z.read('ppt/presentation.xml'))
            self.assertEqual(root.get('embedTrueTypeFonts'), '1')
            self.assertEqual(root.get('saveSubsetFonts'), '0')
            pns = {'p': 'http://schemas.openxmlformats.org/presentationml/2006/main'}
            relns = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
            rels = etree.fromstring(z.read('ppt/_rels/presentation.xml.rels'))
            targets = {r.get('Id'): r.get('Target') for r in rels}
            entries = root.findall('p:embeddedFontLst/p:embeddedFont', pns)
            if report['fonts']:
                self.assertTrue(entries)
            from fontTools.ttLib import TTFont
            for entry in entries:
                family = entry[0].get('typeface')
                for slot in entry[1:]:
                    data = z.read('ppt/' + targets[slot.get('{%s}id' % relns)])
                    bold = etree.QName(slot).localname == 'bold'
                    self.assertEqual(data, face_for(family, bold).read_bytes())
                    with TTFont(io.BytesIO(data)) as font:
                        self.assertIn('glyf', font)
                        self.assertNotIn('fvar', font)
        self.assertNotIn('line_fits', json.dumps(report))

    def test_default_and_environment_opt_in(self):
        from unittest.mock import patch
        with pymupdf.open() as doc:
            doc.new_page().insert_text((50, 100), 'An ordinary title', fontsize=20)
            pdf = doc.tobytes()
        with patch.dict(os.environ, {'PDF_TO_PPTX_FONT_POLICY': 'preserve'}):
            _, report = convert.convert(pdf, dpi=36)
            self.assertEqual(report['fonts'], ['Helvetica'])
            self.assertNotIn('font_embedding', report)
        with patch.dict(os.environ, {'PDF_TO_PPTX_FONT_POLICY': 'poppins'}):
            _, report = convert.convert(pdf, dpi=36)
            self.assertEqual(report['fonts'], ['Poppins'])
            _, report = convert.convert(pdf, dpi=36, font_policy='preserve')
            self.assertEqual(report['fonts'], ['Helvetica'])

    def test_embedding_permissions(self):
        from fonts import editable_embedding
        for flags in (0, 8, 0x100, 0x108):
            self.assertTrue(editable_embedding(flags))
        for flags in (2, 4, 0x200, 0x208, 10):
            self.assertFalse(editable_embedding(flags))

    def test_policy_validation(self):
        with self.assertRaisesRegex(convert.ConvertError, 'font_policy'):
            convert.convert(b'', font_policy='unknown')

    def test_explicit_nonbold_names_not_promoted_by_flag(self):
        from fonts import span_style
        with pymupdf.open() as doc:
            for name in ('Figtree-Medium', 'Inter-Regular', 'Poppins-Light'):
                self.assertEqual(span_style(doc, {'font': name, 'flags': 16}), ('Poppins', False))
            for name in ('Figtree-Bold', 'Figtree-ExtraBold', 'Poppins-SemiBold'):
                self.assertEqual(span_style(doc, {'font': name, 'flags': 0}), ('Poppins', True))

if __name__ == '__main__': unittest.main()
