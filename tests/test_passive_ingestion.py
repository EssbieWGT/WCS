"""Offline regressions: no vendor, tracker, image or publisher network requests."""
import csv
from email.message import EmailMessage
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import criticalmention as cm
from criticalmention_parser import parse_onclusive
import email_safety as safety
import getFunc as gf
import newsFunc as news
import bounded_worker
from mention_identity import match
import request_policy
import tricare_sources as sources
from update_queue import UpdateQueue
import resumable_updates as updates

TRACKER = 'https://u123.ct.sendgrid.net/ls/click?upn=opaque%2BToken&x=1'
TEXT = ('Military Health System beneficiaries gained new access to local care services '
        'following the announcement of expanded appointments and additional support for families.')


def article(**fields):
    return dict(dict(title='DHA expands care access', outlet='Example News',
                     published='2026-12-15T10:00:00-05:00', text=TEXT,
                     link='https://publisher.example/story'), **fields)


class PassiveIngestionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.queue = UpdateQueue(self.root / 'queue.json', {})
        self.archive = self.root / 'archive.csv'
        self.source = dict(kind='criticalmention', url='criticalmention:gmail', provenance=self.temp.name)
        self.state = patch.object(request_policy, 'STATE_PATH', self.root / 'requests.json')
        self.state.start()
        self.addCleanup(self.state.stop)

    def record(self, rows):
        return sources.record_sources(rows, self.source, self.archive, self.queue)

    def save_archive(self, rows):
        with self.archive.open('w', newline='', encoding='utf-8') as stream:
            writer = csv.DictWriter(stream, fieldnames=sorted({k for r in rows for k in r}))
            writer.writeheader()
            writer.writerows(rows)

    def test_legacy_resolver_and_flag_cannot_send_or_use_cached_alias(self):
        with cm.Store(self.temp.name) as store:
            with store.db:
                store.db.execute('INSERT INTO url_aliases VALUES (?,?,?)', (TRACKER, 'https://publisher.example/old', '[]'))
            with patch('requests.get', side_effect=AssertionError('network forbidden')) as get:
                self.assertEqual(cm.resolve_title_url(TRACKER, store, get), TRACKER)
                row, = cm.prepare_mentions([article(original_url=TRACKER, url='https://publisher.example/old',
                                                    link=TRACKER, resolved_url='https://publisher.example/old')],
                                            store, {'resolve_title_links': True})
            get.assert_not_called()
        self.assertEqual(row['original_url'], TRACKER)
        self.assertTrue(row['link'].startswith(TRACKER + '#wcs-cm-record='))
        self.assertNotIn('resolved_url', row)
        self.assertEqual(cm.canonical_url(TRACKER), TRACKER)
        self.assertEqual(gf.clean_google_news_url(TRACKER + '&url=https://example.org'), TRACKER + '&url=https://example.org')

    def test_repeated_email_content_gets_same_local_id_but_distinct_outlet_survives(self):
        with cm.Store(self.temp.name) as store:
            rows = cm.prepare_mentions([article(link=TRACKER, original_url=TRACKER, cm_message_id='a'),
                                        article(link=TRACKER + '2', original_url=TRACKER + '2', cm_message_id='b'),
                                        article(link=TRACKER, original_url=TRACKER, outlet='Other News')], store, {})
        self.assertEqual(rows[0]['link'].split('#')[1], rows[1]['link'].split('#')[1])
        rows = self.record(rows)
        self.assertEqual(rows[0]['link'], rows[1]['link'])
        self.assertNotEqual(rows[0]['link'], rows[2]['link'])

    def test_parser_only_uses_explicit_email_fields_and_discards_remote_assets(self):
        msg = EmailMessage()
        msg.set_content(f'''<img alt="Critical Mention" src="{TRACKER}">
        <link rel="stylesheet" href="https://criticalmention.com/style"><div>
        <h3><a href="{TRACKER}">DHA expands care access</a></h3><table>
        <tr><td>Source</td><td>Example News</td></tr>
        <tr><td>Date Collected</td><td>Dec 15, 2026 10:00 AM EST</td></tr>
        <tr><td>Publication Date</td><td>Dec 14, 2026 8:00 AM EST</td></tr>
        <tr><td>Media type</td><td>web</td></tr>
        <tr><td>Media ID</td><td>media-42</td></tr>
        <tr><td>Publisher URL</td><td><a href="https://publisher.example/story">Original</a></td></tr>
        </table><pre>{TEXT}<img src="{TRACKER}"></pre></div>''', subtype='html')
        with patch('requests.get', side_effect=AssertionError('no network')) as get:
            row, = parse_onclusive(msg.as_bytes(), 'm')
            with cm.Store(self.temp.name) as store:
                row, = cm.prepare_mentions([row], store, {})
        get.assert_not_called()
        self.assertEqual(row['link'], 'https://publisher.example/story')
        self.assertEqual(row['original_url'], TRACKER)
        self.assertEqual(row['media_id'], 'media-42')
        self.assertEqual(row['published_basis'], 'publication_date')
        self.assertEqual(row['image'], '')

    def test_cross_source_match_prefers_existing_publisher_and_retains_attribution(self):
        self.save_archive([article()])
        row, = self.record([article(link=TRACKER, original_url=TRACKER, cm_message_id='cm')])
        self.assertEqual(row['link'], 'https://publisher.example/story')
        with cm.Store(self.temp.name) as store:
            canonical, source, payload = store.db.execute('SELECT * FROM observations').fetchone()
        self.assertEqual(source, 'criticalmention:gmail')
        self.assertEqual(json.loads(payload)['original_url'], TRACKER)
        self.assertEqual(canonical, row['link'])
        # Sidecar evidence survives restart and replay.
        self.queue = UpdateQueue(self.root / 'second.json', {})
        self.assertEqual(self.record([article(link=TRACKER, original_url=TRACKER)])[0]['link'], canonical)

    def test_queued_google_record_can_match_before_article_fetch(self):
        self.queue.add([article()], 'article')
        row, = self.record([article(link=TRACKER)])
        self.assertEqual(row['link'], 'https://publisher.example/story')

    def test_ambiguous_content_and_collection_dates_are_retained_with_hint(self):
        self.save_archive([article()])
        for change in ({'text': TEXT + ' Updated.'}, {'text': 'Short excerpt'},
                       {'published_basis': 'date_collected'}):
            self.queue = UpdateQueue(self.root / 'unused.json', {})
            row, = self.record([article(**dict(change, link=TRACKER))])
            self.assertEqual(row['link'], TRACKER)
            self.assertEqual(row['potential_duplicates'], ['https://publisher.example/story'])

    def test_syndication_dates_and_conflicting_destinations_never_merge(self):
        for change in ({'outlet': 'Other News'}, {'published': '2026-12-14'}, {'text': ''}):
            self.assertFalse(match(article(), article(**change))[0])
        self.save_archive([article(), article(link='https://publisher.example/second')])
        row, = self.record([article(link=TRACKER)])
        self.assertEqual(row['link'], TRACKER)
        self.assertEqual(len(row['potential_duplicates']), 2)

    def test_headline_and_outlet_normalization_requires_substantive_content(self):
        self.assertTrue(match(article(), article(title='DHA EXPANDS: care access!', outlet='EXAMPLE NEWS'))[0])
        self.assertFalse(match(article(text='Same.'), article(text='Same.'))[0])
        self.assertFalse(match(article(text=TEXT + ' Change: -5%.'),
                               article(text=TEXT + ' Change: +5%.'))[0])

    def test_broadcast_identity_needs_airing_and_transcript_or_scoped_clip(self):
        row = article(media_type='radio', station='WXYZ', program='Morning News',
                      content_start='10:00 AM EST', content_end='10:01 AM EST', transcript=TEXT)
        self.assertTrue(match(row, dict(row))[0])
        for change in ({'station': 'OTHER'}, {'program': 'Evening News'},
                       {'content_start': '11:00 AM EST'}, {'transcript': TEXT + ' more'},
                       {'media_type': 'web'}):
            self.assertFalse(match(row, dict(row, **change))[0])
        self.assertFalse(match(dict(row, clip_id='a'), dict(row, clip_id='b'))[0])
        self.assertTrue(match(dict(row, clip_id='a'), dict(row, clip_id='a', transcript='updated'))[0])
        self.assertFalse(match(dict(row, content_start='2026-12-15T10:00:00-05:00'),
                               dict(row, content_start='2026-12-15T10:00:00+05:00'))[0])

    def test_all_article_entry_points_preserve_passive_text_without_browser_or_preview(self):
        row = article(link='https://custom.vendor.example/opaque', passive_email=True, image=TRACKER)
        with patch('requests.get', side_effect=AssertionError('no network')) as get, \
             patch.object(news, '_browser_session', side_effect=AssertionError('no browser')) as browser, \
             patch.object(news, 'run_worker', side_effect=AssertionError('no worker')):
            results = [gf.get_link_preview(row), news.process_articles([row])[0],
                       bounded_worker.fetch_article(row, self.root / 'checkpoint.json')['article']]
        get.assert_not_called()
        browser.assert_not_called()
        for result in results:
            self.assertEqual(result['text'], TEXT)
            self.assertEqual(result['image'], '')

    def test_legacy_pending_article_or_preview_is_passive(self):
        for mode in ('article', 'preview'):
            self.queue = UpdateQueue(self.root / (mode + '.json'), {'sentiment': False})
            self.queue.add([article(link=TRACKER, cm_message_id='old')], mode)
            self.queue.state['items'][0]['stage'] = 'article'
            with patch.object(gf, 'get_link_preview', side_effect=AssertionError('no preview')), \
                 patch.object(news, 'process_articles', side_effect=AssertionError('no fetch')):
                updates._articles(self.queue)
            self.assertEqual(self.queue.state['items'][0]['result']['text'], TEXT)

    def test_request_policy_blocks_vendor_and_tracker_hosts_and_subdomains(self):
        for url in (TRACKER, 'https://app.criticalmention.com/clip', 'https://criticalmention.com./',
                    'https://onclusive.com/image', 'https://sendgrid.net/pixel'):
            with patch('requests.get', side_effect=AssertionError('forbidden')) as get:
                self.assertTrue(request_policy.skip_reason(url))
                with self.assertRaises(ValueError):
                    safety.guarded_get(url)
                self.assertEqual(gf.get_link_preview(article(link=url))['text'], TEXT)
            get.assert_not_called()
            with patch.object(news, 'run_worker', side_effect=AssertionError('no worker')):
                self.assertEqual(news.fetch_article_with_playwright(url), '')

    def test_http_redirect_chain_checks_every_destination_before_request(self):
        first = Mock(status_code=302, headers={'Location': '/second'})
        second = Mock(status_code=302, headers={'Location': TRACKER})
        with patch('requests.get', side_effect=[first, second]) as get:
            with self.assertRaises(ValueError):
                safety.guarded_get('https://publisher.example/first')
        self.assertEqual([call.args[0] for call in get.call_args_list],
                         ['https://publisher.example/first', 'https://publisher.example/second'])
        self.assertTrue(all(call.kwargs['allow_redirects'] is False for call in get.call_args_list))
        first.close.assert_called_once()
        second.close.assert_called_once()

    def test_browser_blocks_documents_assets_and_server_redirects(self):
        pacing = patch.object(request_policy, 'before_request', return_value=True)
        pacing.start()
        self.addCleanup(pacing.stop)
        for kind in ('document', 'image', 'script'):
            page = Mock()
            page.content.return_value = '<article>Publisher body</article>'
            page.url = 'https://publisher.example/story'
            browser = Mock()
            browser.new_context.return_value.new_page.return_value = page
            route = Mock()
            route.request.url = page.url
            route.request.method = 'GET'
            route.request.resource_type = kind
            route.request.frame = page.main_frame
            route.fetch.side_effect = [Mock(status=302, headers={'location': '/next'}),
                                       Mock(status=302, headers={'location': TRACKER})]
            def navigate(*args, **kwargs):
                page.route.call_args.args[1](route)
            page.goto.side_effect = navigate
            news._fetch_article_with_browser(page.url, browser)
            self.assertEqual(route.fetch.call_count, 2)
            self.assertTrue(all(call.kwargs['max_redirects'] == 0 for call in route.fetch.call_args_list))
            route.abort.assert_called_once()
            route.fulfill.assert_not_called()
            route.continue_.assert_not_called()
            self.assertEqual(browser.new_context.call_args.kwargs['service_workers'], 'block')


if __name__ == '__main__':
    unittest.main()
