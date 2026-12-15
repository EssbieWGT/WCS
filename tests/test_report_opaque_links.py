from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import tricareReport


class ReportLinkTests(unittest.TestCase):
    def test_tracking_identifiers_and_distinct_clip_fragments_are_opaque(self):
        original = 'https://u.ct.sendgrid.net/ls/click?token=abc%2Bxyz&not=1&utm_source=opaque'
        self.assertEqual(tricareReport.url_key(original), original)
        self.assertNotEqual(tricareReport.url_key(original+'#wcs-cm-record=a'),
                            tricareReport.url_key(original+'#wcs-cm-record=b'))

    def test_existing_publisher_normalization_and_invalid_url_rules_remain(self):
        self.assertEqual(tricareReport.url_key('https://example.com/a?id=1&utm_source=feed'),
                         'https://example.com/a?id=1')
        self.assertEqual(tricareReport.url_key('javascript:alert(1)'), '')


if __name__ == '__main__':
    unittest.main()
