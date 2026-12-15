"""Sanitized structural fixtures derived from inspected Onclusive alerts.

Real samples covered web/radio and single mentions. Multi-mention and television
cases below are constructed extensions, not claims of observed vendor formats.
"""
from email.message import EmailMessage
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from criticalmention_parser import parse_onclusive

def mention(media='web', title='DHA improves access', extra=''):
    labels = {'Source': 'Test outlet', 'Market': 'USA',
              'Date Collected': 'Dec 15, 2026, 10:15 AM EST',
              'Media type': media, 'Sentiment': 'positive',
              'Audience': '1,234', 'Publicity': '$20'}
    if media in ('radio', 'television'):
        labels.update({'Station': 'TEST-FM', 'Program': 'Morning News', 'Clip Length': '60.0',
                       'Content Start': '10:15 AM EST', 'Content End': '10:16 AM EST'})
    pairs = ''.join(f'<tr><td>{k}</td><td>{v}</td></tr>' for k,v in labels.items())
    return f'<div><table><tr><td><h3><strong>1</strong><a href="https://example.com/story">{title}</a></h3></td></tr></table><table>{pairs}</table><pre>Access to <strong>TRICARE</strong> care improved.</pre>{extra}</div>'

def mail(content):
    m = EmailMessage()
    m.set_content('<html><img alt="Critical Mention" src="https://example.com/logo.png">' + content + '</html>', subtype='html')
    return m.as_bytes()

class VendorParserTests(unittest.TestCase):
    def test_web_fields_timezone_and_collection_basis(self):
        row, = parse_onclusive(mail(mention()), 'm')
        self.assertEqual(row['outlet'], 'Test outlet')
        self.assertEqual(row['published'], '2026-12-15T10:15:00-05:00')
        self.assertEqual(row['published_basis'], 'date_collected')
        self.assertEqual(row['audience'], '1,234')
        self.assertEqual(row['publicity_value'], '$20')
        self.assertEqual(row['vendor_sentiment'], 'positive')
        self.assertIn('TRICARE care', row['text'])
        self.assertNotIn('clip_id', row)

    def test_constructed_multi_mention_preserves_every_block(self):
        rows = parse_onclusive(mail(mention() + mention('radio')), 'm')
        self.assertEqual(len(rows), 2)
        self.assertEqual([r['media_type'] for r in rows], ['web', 'radio'])

    def test_radio_and_constructed_television_keep_program_and_identity(self):
        for media in ('radio','television'):
            row, = parse_onclusive(mail(mention(media)), 'm')
            self.assertEqual(row['program'], 'Morning News')
            self.assertEqual(row['station'], 'TEST-FM')
            self.assertTrue(row['derived_clip_key'])
            self.assertEqual(row['transcript'], row['text'])

    def test_unknown_media_is_retained_without_guessing(self):
        row, = parse_onclusive(mail(mention('podcast')), 'm')
        self.assertEqual(row['media_type'], 'podcast')

    def test_changed_layout_does_not_partially_accept_email(self):
        with self.assertRaises(ValueError):
            parse_onclusive(mail(mention() + '<div><h3>Missing fields</h3></div>'), 'm')

    def test_broadcast_missing_airtime_is_held(self):
        content = mention('radio').replace('<tr><td>Content Start</td><td>10:15 AM EST</td></tr>', '')
        with self.assertRaises(ValueError):
            parse_onclusive(mail(content), 'm')

    def test_absent_excerpt_is_not_silently_dropped(self):
        content = mention().replace('<pre>Access to <strong>TRICARE</strong> care improved.</pre>', '')
        with self.assertRaises(ValueError):
            parse_onclusive(mail(content), 'm')

if __name__ == '__main__':
    unittest.main()
