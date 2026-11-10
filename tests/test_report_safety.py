"""Public report normalization must survive converter and worker boundaries."""
import unittest

from report_safety import safe_report


class ReportSafetyTests(unittest.TestCase):
    def test_sanitization_is_idempotent(self):
        report = {
            'pages': 1,
            'text_boxes': 2,
            'fonts': ['Poppins', 'private-font-name'],
            'font_policy': 'poppins',
            'layout_diagnostics': [{
                'page': 1,
                'line_fits': [{'minimum_size_ratio': 0.9, 'text': 'private source text'}],
                'underline_repair': {'repaired': 1, 'ambiguous': 0},
            }],
        }
        first = safe_report(report)
        self.assertEqual(first['layout_diagnostics'][0]['lines'], 1)
        self.assertEqual(first, safe_report(first))
        self.assertNotIn('private', repr(first))


if __name__ == '__main__':
    unittest.main()
