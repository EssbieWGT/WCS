"""Purpose-based screening: sanitized captured excerpts plus adversarial controls."""
import contextlib
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import aiFunc as ai
import criticalmention as cm
import resumable_updates as updates
import tricare_screening as screening
import tricare_sources as sources
from update_queue import UpdateQueue


def row(text, title='Coverage item', **fields):
    return dict(title=title, text=text, description=text, link='https://example.org/item', **fields)


class CommercialTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.cfg = dict(work_root=str(self.root), analytical_relevance=True)
        self.client = Mock()
        self.client.generate.return_value = {'response': 'interested'}
        for mocker in (patch.object(sources, 'config', return_value=self.cfg),
                       patch.object(ai.ollama, 'Client', return_value=self.client)):
            mocker.start()
            self.addCleanup(mocker.stop)
        output = contextlib.redirect_stdout(io.StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    def captured(self):
        return json.loads((Path(__file__).parent / 'fixtures' / 'tricare-commercial.json').read_text(encoding='utf-8'))

    def test_actual_captured_patterns_and_legitimate_controls(self):
        for case in self.captured():
            with self.subTest(case=case['title']):
                result = screening.deterministic(case)
                self.assertEqual(result[0] if result else None, case['expected_rule'])

    def test_rules_and_cached_rejections_never_call_model(self):
        items = [case for case in self.captured() if case['expected_rule']]
        decisions = Mock()
        self.assertEqual(sources.classifier(items, on_decision=decisions), [])
        self.assertEqual(decisions.call_count, len(items))
        self.client.generate.assert_not_called()
        with patch.object(screening, 'deterministic', side_effect=AssertionError('must use cache')):
            self.assertEqual(sources.classifier(items), [])
        self.client.generate.assert_not_called()
        with screening.Audit(sources.screening_path(self.cfg), sources.screening_policy(self.cfg)) as audit:
            records = audit.db.execute('SELECT outcome,criterion,payload FROM screening').fetchall()
        self.assertEqual(len(records), len(items))
        self.assertTrue(all(outcome == 'excluded' and json.loads(payload)['text'] for outcome, _, payload in records))

    def test_changed_content_is_reconsidered_and_policy_versions_are_separate(self):
        ad = row('We accept Medicare Medicaid and TRICARE. Call today to make an appointment.')
        sources.classifier([ad])
        changed = dict(ad, text='TRICARE eligibility changes next month. Independent coverage guidance.',
                       description='TRICARE eligibility changes next month.')
        self.assertEqual(sources.classifier([changed]), [changed])
        with screening.Audit(sources.screening_path(self.cfg), 'future-policy') as audit:
            self.assertIsNone(audit.excluded(ad))

    def test_same_relevance_call_returns_auditable_commercial_category(self):
        self.client.generate.return_value = {'response': 'exclude:investor_relations'}
        item = row('Quarterly earnings call discusses stock performance and mentions TRICARE.')
        self.assertEqual(sources.classifier([item]), [])
        self.client.generate.assert_called_once()
        self.assertIn('TRICARE COMMERCIAL SCREENING', self.client.generate.call_args.kwargs['prompt'])
        with screening.Audit(sources.screening_path(self.cfg), sources.screening_policy(self.cfg)) as audit:
            self.assertEqual(audit.excluded(item)[0], 'investor_relations')
        sources.classifier([item])
        self.client.generate.assert_called_once()
        self.assertFalse((self.root / 'masterdata/TricareNo.csv').exists())
        self.cfg['commercial_screening'] = False
        self.client.generate.return_value = {'response': 'interested'}
        self.assertEqual(sources.classifier([item]), [item])
        self.assertEqual(self.client.generate.call_count, 2)

    def test_uncertain_or_malformed_model_answer_stays_pending_not_rejected(self):
        for answer in ('uncertain', 'I think this might be a commercial', 'exclude:unknown'):
            item = row('A short ambiguous excerpt about a pharmacy.', title=answer)
            self.client.generate.return_value = {'response': answer}
            decisions = Mock()
            self.assertEqual(sources.classifier([item], on_decision=decisions), [])
            decisions.assert_called_once_with(item, 'failed')
            with screening.Audit(sources.screening_path(self.cfg), sources.screening_policy(self.cfg)) as audit:
                self.assertIsNone(audit.excluded(item))
        self.assertFalse((self.root / 'masterdata/TricareNo.csv').exists())

    def test_protected_commercial_entity_reporting_and_announcements(self):
        examples = (
            ('Humana contractor performance', 'An investigation of Humana contractor performance under TRICARE found claims processing delays.'),
            ('Express Scripts pharmacy access', 'TRICARE pharmacy access changes affect prescriptions. Patients report problems.'),
            ('Contractor announcement', 'Our services help families. TRICARE coverage changes begin January 1; copays decrease. Call today for enrollment information.'),
            ('Drug coverage news', 'Independent reporting says TRICARE now covers a pharmaceutical product under changed eligibility rules.'),
            ('Government care notice', 'TRICARE eligibility changes for retirees. Call today with questions.'),
            ('MHS coverage notice', 'MHS coverage changes next month. Our services help; call today.'),
            ('Reported advertising investigation', 'The reporter investigated a hospital ad saying we accept TRICARE and call today. Patients report false promises.'),
        )
        for title, text in examples:
            with self.subTest(title=title):
                self.assertIsNone(screening.deterministic(row(text, title)))

    def test_retail_and_labelled_sponsored_content_require_purpose_evidence(self):
        self.assertEqual(screening.deterministic(row('DHA capsules. Add to cart. SKU 42. In stock.'))[0], 'product_listing')
        self.assertIsNone(screening.deterministic(row('The reporter said the DHA capsules product listing contains a misleading claim.')))
        self.assertEqual(screening.deterministic(row('Our services help you. Book now.', 'Sponsored content: Our clinic'))[0], 'sponsored_content')
        self.assertIsNone(screening.deterministic(row('TRICARE benefits change this year.', 'Sponsored content: Benefits guide')))

    def test_rules_do_not_depend_on_publisher_or_reject_all_broadcasts(self):
        ad = row('We accept Medicare and TRICARE. Call today to make an appointment.', media_type='television')
        for outlet in ('PR Newswire', 'Government information', 'Independent news'):
            self.assertEqual(screening.deterministic(dict(ad, outlet=outlet))[0], 'broadcast_ad')
        self.assertIsNone(screening.deterministic(row(
            'The reporter investigated TRICARE claims processing problems at a contractor.', media_type='television')))

    def test_paid_content_on_reddit_still_receives_purpose_classification(self):
        item = row('Military families use this program.', 'Sponsored content: New program')
        item['link'] = 'https://www.reddit.com/r/TRICARE/comments/promotion'
        self.client.generate.return_value = {'response': 'exclude:sponsored_content'}
        self.assertEqual(sources.classifier([item]), [])
        self.client.generate.assert_called_once()

    def test_all_model_criteria_parse_without_an_extra_call(self):
        for criterion in screening.CRITERIA:
            item = {}
            self.assertEqual(screening.parse_answer(item, 'exclude:' + criterion), 'exclude')
            self.assertEqual(item['screening_reason'], criterion)

    def test_collection_screening_keeps_ads_out_of_normal_queue_and_preserves_source(self):
        cases = self.captured()
        ad = dict(next(c for c in cases if c['expected_rule'] == 'broadcast_ad'), cm_message_id='local',
                  original_url='https://u.ct.sendgrid.net/opaque')
        news = dict(next(c for c in cases if c['expected_rule'] is None), link='https://example.org/news')
        queue = UpdateQueue(self.root / 'queue.json', {'archive': str(self.root / 'archive.csv')})
        source = dict(kind='criticalmention', config={}, url='criticalmention:gmail', provenance=str(self.root),
                      tricare_screening=sources.screening_path(self.cfg), screening_policy=sources.screening_policy(self.cfg))
        with patch.object(cm, 'collect', return_value=[ad, news]), patch('requests.get', side_effect=AssertionError('no network')):
            updates._collect(queue, source)
        self.assertEqual(len(queue.state['items']), 1)
        self.assertEqual(queue.state['items'][0]['row']['title'], news['title'])
        with cm.Store(self.root) as store:
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM observations').fetchone()[0], 2)

    def test_feature_rollback_restores_existing_classifier_and_other_workflows(self):
        self.cfg['commercial_screening'] = False
        ad = next(c for c in self.captured() if c['expected_rule'])
        self.assertEqual(sources.classifier([ad]), [ad])
        self.client.generate.assert_called_once()
        self.assertNotIn('TRICARE COMMERCIAL SCREENING', self.client.generate.call_args.kwargs['prompt'])
        self.assertFalse(Path(sources.screening_path(self.cfg)).exists())
        self.client.generate.reset_mock()
        ai.ai_filter_engine([row('Our clinic accepts TRICARE. Call today.')], ai.prompt_c2es,
                            reject_path=str(self.root / 'other.csv'))
        self.client.generate.assert_called_once()

    def test_nontricare_source_has_no_screening_hook(self):
        ad = next(c for c in self.captured() if c['expected_rule'])
        queue = UpdateQueue(self.root / 'other-queue.json', {'archive': str(self.root / 'archive.csv')})
        with patch.object(updates.gf, 'get_multi_feed', return_value=[ad]), \
             patch.object(updates.gf, 'filter_entries_by_link', side_effect=lambda rows: rows):
            updates._collect(queue, {'url': 'other-feed'})
        self.assertEqual(len(queue.state['items']), 1)
        self.assertFalse(Path(sources.screening_path(self.cfg)).exists())

    def test_rollback_also_disables_previously_saved_source_marker(self):
        self.cfg['commercial_screening'] = False
        ad = next(c for c in self.captured() if c['expected_rule'])
        queue = UpdateQueue(self.root / 'old-queue.json', {'archive': str(self.root / 'archive.csv')})
        with patch.object(cm, 'collect', return_value=[ad]):
            updates._collect(queue, dict(kind='criticalmention', config={}, url='gmail',
                                        tricare_screening=sources.screening_path(self.cfg)))
        self.assertEqual(len(queue.state['items']), 1)
        self.assertFalse(Path(sources.screening_path(self.cfg)).exists())

    def test_uncertain_record_survives_pipeline_without_counting_as_news(self):
        self.client.generate.return_value = {'response': 'uncertain'}
        for folder in ('masterdata', 'data', 'uploads', 'timestamps'):
            (self.root / folder).mkdir(exist_ok=True)
        item = row('Ambiguous short transcript.', cm_message_id='pending')
        options = dict(archive=str(self.root / 'masterdata/tricare.csv'),
                       data=str(self.root / 'data/tricare.csv'), uploads=str(self.root / 'uploads/tricare.csv'),
                       timestamps=str(self.root / 'timestamps/tricare.json'),
                       rejects=str(self.root / 'masterdata/TricareNo.csv'),
                       sources=lambda: [dict(kind='criticalmention', config={}, url='gmail')],
                       classifier=sources.classifier)
        with patch.object(cm, 'collect', return_value=[item]):
            self.assertEqual(updates.run_update('screening-control', **options), 75)
        self.assertFalse(Path(options['archive']).exists())
        timestamp = json.loads(Path(options['timestamps']).read_text())[-1]
        self.assertEqual(timestamp['entries'], 0)
        self.assertEqual(timestamp['pending'], 1)
        pending = UpdateQueue(self.root / 'masterdata/pending/screening-control.json')
        self.assertEqual(pending.state['items'][0]['stage'], 'review')


if __name__ == '__main__':
    unittest.main()
