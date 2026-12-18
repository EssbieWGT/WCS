"""Synthetic transport/layout fixtures; these are NOT representative vendor emails."""
import base64
from email.message import EmailMessage
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import criticalmention as cm
import tricare_sources as ts
from update_queue import UpdateQueue, update_lock, UpdateBusy
import resumable_updates as updates

PROFILE = {'mention_selector': 'article', 'fields': {
    name: {'selector': '.' + name, **({'attribute': 'href'} if name == 'url' else {})}
    for name in ('title', 'url', 'outlet', 'published', 'media_type', 'clip_id', 'transcript')
}}

def mail(html=None, subject=cm.PREFIX + ' Sample', sender='alerts@example.com'):
    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = sender
    msg.set_content('Synthetic fixture')
    if html is not None:
        msg.add_alternative(html, subtype='html')
    return msg.as_bytes()

def block(url='https://paper.example/story', clip='a', media='Online'):
    return f'''<article><b class="title">DHA care access</b><a class="url" href="{url}">link</a>
    <i class="outlet">Example paper</i><time class="published">2026-12-15T09:00:00-05:00</time>
    <span class="media_type">{media}</span><span class="clip_id">{clip}</span>
    <p class="transcript">Military Health System beneficiaries describe care access.</p></article>'''

class IngestionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cfg = dict(state_dir=self.temp.name, expected_sender='alerts@example.com',
                        parser_verified=True, parser=PROFILE)
        self.store = cm.Store(self.temp.name)
        self.addCleanup(self.store.db.close)

    def test_default_disabled_and_all_feeds_opt_in(self):
        with patch.dict('os.environ', {}, clear=True):
            self.assertEqual([s['url'] for s in ts.sources()], ts.FEEDS[:1])
            self.assertEqual(ts.work_path('masterdata/tricare.csv'), './masterdata/tricare.csv')
        with patch.object(ts, 'config', return_value={'feeds_enabled': True}):
            self.assertEqual([s['url'] for s in ts.sources()], ts.FEEDS)

    def test_prefix_is_verified_against_decoded_header(self):
        self.assertFalse(self.store.save_mail('wrong', mail(subject='Re: ' + cm.PREFIX)))
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM messages').fetchone()[0], 0)

    def test_duplicate_mail_and_repeated_extraction_are_idempotent(self):
        raw = mail(block() + block('https://other.example/story', 'b'))
        self.store.save_mail('one', raw)
        self.store.save_mail('one', raw)
        cm.extract_pending(self.store, self.cfg)
        cm.extract_pending(self.store, self.cfg)
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM mentions').fetchone()[0], 2)
        self.assertEqual(self.store.raw_path('one').read_bytes(), raw)

    def test_existing_raw_email_cannot_be_overwritten(self):
        raw = mail(block())
        self.store.save_mail('one', raw)
        with self.assertRaises(ValueError):
            self.store.save_mail('one', mail(block(clip='different')))
        self.assertEqual(self.store.raw_path('one').read_bytes(), raw)

    def test_isolated_relevance_never_writes_production_rejects(self):
        import aiFunc as ai
        with patch.object(ts, 'config', return_value={'work_root': self.temp.name}), \
             patch.object(ai, 'ai_filter_engine', return_value=[]) as engine:
            ts.classifier([dict(title='DHA care access', description='Military health coverage',
                                link='https://example.com/coverage')])
        self.assertEqual(engine.call_args.args[3], str(Path(self.temp.name) / 'masterdata/TricareNo.csv'))

    def test_non_private_repository_state_is_rejected(self):
        with self.assertRaises(ValueError):
            cm.private_path(Path(__file__).resolve().parents[1] / 'unsafe-state')

    def oauth_modules(self, account):
        credentials = SimpleNamespace(valid=True, scopes=[cm.SCOPE], granted_scopes=[cm.SCOPE],
                                      to_json=lambda: json.dumps({'scopes': [cm.SCOPE]}))
        flow = Mock()
        flow.run_local_server.return_value = credentials
        installed = Mock()
        installed.from_client_secrets_file.return_value = flow
        service = Mock()
        service.users.return_value.getProfile.return_value.execute.return_value = {'emailAddress': account}
        modules = {
            'google.oauth2.credentials': SimpleNamespace(Credentials=Mock()),
            'google.auth.transport.requests': SimpleNamespace(Request=Mock()),
            'google_auth_oauthlib.flow': SimpleNamespace(InstalledAppFlow=installed),
            'googleapiclient.discovery': SimpleNamespace(build=Mock(return_value=service)),
            'google_auth_httplib2': SimpleNamespace(AuthorizedHttp=Mock()),
            'httplib2': SimpleNamespace(Http=Mock()),
        }
        return modules, flow

    def test_oauth_requests_readonly_for_dedicated_account_before_saving(self):
        modules, flow = self.oauth_modules(cm.MAILBOX)
        token = Path(self.temp.name) / 'token.json'
        cfg = dict(token_file=str(token), credentials_file=str(Path(self.temp.name)/'client.json'))
        with patch.dict(sys.modules, modules):
            cm.gmail_service(cfg, authorize=True)
        self.assertEqual(json.loads(token.read_text())['scopes'], [cm.SCOPE])
        self.assertEqual(flow.run_local_server.call_args.kwargs['login_hint'], cm.MAILBOX)
        self.assertEqual(modules['google_auth_oauthlib.flow'].InstalledAppFlow.from_client_secrets_file.call_args.args[1], [cm.SCOPE])

    def test_oauth_wrong_account_does_not_save_token(self):
        modules, flow = self.oauth_modules('wrong@example.com')
        token = Path(self.temp.name) / 'token.json'
        cfg = dict(token_file=str(token), credentials_file=str(Path(self.temp.name)/'client.json'))
        with patch.dict(sys.modules, modules), self.assertRaisesRegex(ValueError, 'dedicated'):
            cm.gmail_service(cfg, authorize=True)
        self.assertFalse(token.exists())

    def test_sender_and_profile_gate_never_discard_mail(self):
        self.store.save_mail('one', mail(block()))
        cm.extract_pending(self.store, dict(self.cfg, parser_verified=False))
        self.assertEqual(self.store.db.execute('SELECT status FROM messages').fetchone()[0], 'captured')
        cm.extract_pending(self.store, dict(self.cfg, expected_sender='other@example.com'))
        self.assertEqual(self.store.db.execute('SELECT status FROM messages').fetchone()[0], 'held')
        cm.extract_pending(self.store, self.cfg)
        self.assertEqual(self.store.db.execute('SELECT status FROM messages').fetchone()[0], 'parsed')

    def test_partial_email_parse_is_atomic_and_retryable(self):
        self.store.save_mail('one', mail(block() + '<article>Unknown format</article>'))
        cm.extract_pending(self.store, self.cfg)
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM mentions').fetchone()[0], 0)
        self.assertEqual(self.store.db.execute('SELECT status FROM messages').fetchone()[0], 'held')
        self.assertTrue(self.store.raw_path('one').exists())

    def test_no_matches_and_plain_text_are_held(self):
        for raw in (mail('<p>Changed layout</p>'), mail()):
            with self.assertRaises(ValueError):
                cm.parse_mail(raw, PROFILE, 'x')

    def test_audit_tampering_is_detected(self):
        self.store.save_mail('one', mail(block()))
        self.store.raw_path('one').write_bytes(b'changed')
        cm.extract_pending(self.store, self.cfg)
        self.assertIn('hash mismatch', self.store.db.execute('SELECT error FROM messages').fetchone()[0])

    def test_broadcast_clips_keep_distinct_ids(self):
        rows = cm.parse_mail(mail(block(clip='a', media='Radio') + block(clip='b', media='Radio')), PROFILE, 'one')
        self.assertNotEqual(cm.canonical_url(rows[0]['url']), cm.canonical_url(rows[1]['url']))
        with self.assertRaises(ValueError):
            cm.parse_mail(mail(block(clip='', media='Radio')), PROFILE, 'one')

    def test_exact_url_matching_does_not_merge_syndicated_outlets(self):
        self.assertEqual(cm.canonical_url('https://paper.example/a?id=1&utm_source=x#foo'),
                         cm.canonical_url('https://paper.example/a?id=1'))
        self.assertNotEqual(cm.canonical_url('https://paper.example/a?id=1'),
                            cm.canonical_url('https://paper.example/a?id=2'))
        self.assertNotEqual(cm.canonical_url('https://paper.example/a'),
                            cm.canonical_url('https://other.example/a'))

    def test_pagination_and_capture_recovery(self):
        service = Mock()
        api = service.users.return_value.messages.return_value
        api.list.return_value.execute.side_effect = [
            {'messages': [{'id': 'one'}], 'nextPageToken': 'next'}, {'messages': [{'id': 'two'}]}]
        raw = base64.urlsafe_b64encode(mail(block())).decode()
        api.get.return_value.execute.side_effect = [{'raw': raw}, RuntimeError('failed')]
        with self.assertRaises(RuntimeError):
            cm.capture(service, self.store)
        self.assertEqual(self.store.db.execute('SELECT id FROM messages').fetchall(), [('one',)])
        api.list.return_value.execute.side_effect = [{'messages': [{'id': 'one'}, {'id': 'two'}]}]
        api.get.return_value.execute.side_effect = [{'raw': raw}]
        cm.capture(service, self.store)
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM messages').fetchone()[0], 2)
        self.assertEqual(api.get.call_count, 3)
        self.assertEqual(api.list.call_args_list[1].kwargs['pageToken'], 'next')
        self.assertTrue(all(c.kwargs['format'] == 'raw' for c in api.get.call_args_list))

    def test_only_transient_errors_are_retried(self):
        request = Mock()
        error = RuntimeError('busy')
        error.resp = SimpleNamespace(status=429)
        request.execute.side_effect = [error, {'ok': True}]
        with patch.object(cm.time, 'sleep'):
            self.assertEqual(cm.execute(request), {'ok': True})
        error.resp.status = 401
        request.execute.side_effect = error
        with self.assertRaises(RuntimeError):
            cm.execute(request)

    def test_cross_source_provenance_and_clip_ids(self):
        archive = Path(self.temp.name) / 'archive.csv'
        archive.write_text('url\nhttps://paper.example/story\n')
        queue = UpdateQueue(Path(self.temp.name) / 'pending.json', {})
        source = dict(provenance=self.temp.name, url='gmail')
        rows = ts.record_sources([dict(link='https://paper.example/story?utm_source=cm', clip_id='one')], source, archive, queue)
        self.assertEqual(rows[0]['link'], 'https://paper.example/story')
        rows = ts.record_sources([dict(link='https://redirect.example/story', clip_id='one')], source, archive, queue)
        self.assertEqual(rows[0]['link'], 'https://paper.example/story')
        source['url'] = 'google-feed'
        ts.record_sources([dict(link='https://paper.example/story')], source, archive, queue)
        self.assertEqual(self.store.db.execute('SELECT COUNT(DISTINCT source) FROM observations').fetchone()[0], 2)

    def test_gmail_failure_does_not_block_existing_collector(self):
        queue = UpdateQueue(Path(self.temp.name) / 'pending.json', {})
        with patch.object(cm, 'collect', side_effect=RuntimeError('offline')):
            updates._collect(queue, {'kind': 'criticalmention', 'config': {}})
        self.assertEqual(queue.state['items'], [])

    def test_complete_google_collection_publishes_local_export_when_gmail_fails(self):
        root = Path(self.temp.name)
        for folder in ('masterdata', 'data', 'uploads', 'timestamps'):
            (root / folder).mkdir(exist_ok=True)
        item = dict(title='TRICARE benefits update', name='Google Alerts',
                    link='https://publisher.example/benefits', url='https://publisher.example/benefits',
                    date='2026-12-15T10:00:00-05:00', published='2026-12-15T10:00:00-05:00',
                    text='Coverage guidance', description='Coverage guidance', firstEyes='2026-12-15T10:01:00')
        def accept(rows, on_decision, **kwargs):
            for row in rows:
                on_decision(row, 'accepted')
        with patch.object(cm, 'collect', side_effect=RuntimeError('Gmail unavailable')), \
             patch.object(updates.gf, 'get_multi_feed', return_value=[item]), \
             patch.object(updates.gf, 'filter_entries_by_link', side_effect=lambda rows: rows):
            result = updates.run_update('gmail-failure-control', archive=str(root/'masterdata/tricare.csv'),
                data=str(root/'data/tricare.csv'), uploads=str(root/'uploads/tricare.csv'),
                timestamps=str(root/'timestamps/tricare.json'), classifier=accept,
                sources=lambda: [dict(url='google-feed', mode='ready'), dict(kind='criticalmention', config={})])
        self.assertEqual(result, 0)
        saved = updates.gf.pd.read_csv(root/'masterdata/tricare.csv')
        self.assertEqual(saved.url.tolist(), [item['url']])

    def test_optional_target_sentiment_is_strict_and_uses_transcript(self):
        import aiFunc as ai
        client = Mock()
        client.generate.return_value = {'response': 'Explanation 1 then -1'}
        with patch.object(ts, 'config', return_value={'target_sentiment': True}), patch.object(ai.ollama, 'Client', return_value=client):
            self.assertEqual(ai.tricare_sentiment_analysis([{'text': 'Directory errors prevented access.'}]), [0])
        self.assertIn('Directory errors', client.generate.call_args.kwargs['prompt'])

    def test_repeated_combined_runs_publish_once_and_preserve_syndication(self):
        import aiFunc as ai
        import newsFunc as nf
        root = Path(self.temp.name)
        for directory in ('masterdata', 'data', 'uploads', 'timestamps'):
            (root / directory).mkdir()
        rows = cm.parse_mail(mail(block() + block('https://other.example/story', 'b')), PROFILE, 'm')
        source = dict(url='test-feed', mode='ready', provenance=self.temp.name)
        cm_source = dict(kind='criticalmention', url='criticalmention:gmail', config=self.cfg, provenance=self.temp.name)
        def accept(items, on_decision, **kwargs):
            for row in items:
                on_decision(row, 'accepted')
        kwargs = dict(archive=str(root/'masterdata/tricare.csv'), data=str(root/'data/tricare.csv'),
                      uploads=str(root/'uploads/tricare.csv'), timestamps=str(root/'timestamps/tricareTS.json'),
                      sources=lambda: [source, cm_source], classifier=accept, sentiment=True, days=365)
        with patch.object(updates.gf, 'get_multi_feed', side_effect=lambda _: [dict(rows[0])]), \
             patch.object(updates.gf, 'filter_entries_by_link', side_effect=lambda items: items), \
             patch.object(cm, 'collect', side_effect=lambda _: [dict(r) for r in rows]), \
             patch.object(ai, 'tricare_sentiment_analysis', return_value=[0]), \
             patch.object(nf, 'save_scraped_data'):
            self.assertEqual(updates.run_update('tricare', **kwargs), 0)
            self.assertEqual(updates.run_update('tricare', **kwargs), 0)
        saved = updates.gf.pd.read_csv(kwargs['archive'])
        self.assertEqual(len(saved), 2)
        self.assertEqual(len(updates.gf.pd.read_csv(kwargs['uploads'])), 2)
        self.assertEqual(set(saved.url), {r['url'] for r in rows})
        self.assertNotIn('clip_id', saved.columns)
        self.assertEqual(self.store.db.execute('SELECT COUNT(DISTINCT source) FROM observations').fetchone()[0], 2)

if __name__ == '__main__':
    unittest.main()
