import csv
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import tricare_quality as quality
import tricare_sources as sources
import resumable_updates as updates
from update_queue import UpdateQueue


TEXT = ' '.join('A reporter describes patient number %s facing a distinct administrative decision about treatment coverage.' % i for i in range(20))


def row(**kw):
    return dict(dict(title='TRICARE coverage decisions', text=TEXT, url='https://publisher.test/story',
                     link='https://publisher.test/story', published='2026-12-18T10:00:00+00:00',
                     authors='Jane Reporter', outlet='Publisher', error='N'), **kw)


class QualityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        config = patch.object(sources, 'config', return_value=dict(work_root=str(self.root), quality_pipeline=True, quality_context_llm=False))
        config.start()
        self.addCleanup(config.stop)

    def test_domain_boundaries_and_uncertain_recall(self):
        for url in ('https://rlxc.plan.io/x','https://sub.rlxc.plan.io/x'):
            self.assertFalse(quality.relevance(row(url=url))['retain'])
        for url in ('https://dvidshub.net/a','https://www.dvidshub.net/a','https://x.dvidshub.net/a','https://dvidshub.net.evil.test/a','https://example.test/dvidshub.net'):
            self.assertTrue(quality.relevance(row(url=url))['retain'])
        decision = quality.relevance(row(title='Unclear item',text='Access denied. Automated bots are blocked.',description='Potential coverage issue'))
        self.assertTrue(decision['retain'])
        self.assertEqual(decision['level'],'insufficient_evidence')

    def test_added_publisher_blacklist_covers_subdomains_and_cached_work(self):
        for domain in ('mccareer.org','clearancejobs.com','patch.com','flippingbook.com','indeed.com','hiringcafe.com'):
            for url in ('https://'+domain+'/story','https://news.'+domain+'/story'):
                candidate=row(url=url)
                self.assertFalse(quality.relevance(candidate)['retain'])
                with patch('ollama.Client') as client:
                    self.assertFalse(quality.review_result(candidate,candidate.copy()))
                client.assert_not_called()
            self.assertTrue(quality.relevance(row(url='https://'+domain+'.example.org/story'))['retain'])
            self.assertTrue(quality.relevance(row(title='TRICARE coverage mentions '+domain))['retain'])
            self.assertFalse(quality.relevance(row(url='https://ct.sendgrid.net/opaque',outlet='WWW.'+domain.upper()))['retain'])

    def test_flippingbook_publisher_label_is_blocked_behind_opaque_links(self):
        for label in ('FlippingBook',' flippingbook ','FLIPPINGBOOK'):
            self.assertFalse(quality.relevance(row(url='https://ct.sendgrid.net/opaque',outlet=label))['retain'])
        self.assertTrue(quality.relevance(row(title='TRICARE story mentions FlippingBook',outlet='Independent publisher'))['retain'])
        self.assertTrue(quality.relevance(row(outlet='FlippingBook mentioned by publisher'))['retain'])

    def test_job_listings_are_excluded_without_excluding_workforce_reporting(self):
        listings=[
            row(title='Psychiatrist at Defense Health Agency',url='https://www.marithealth.com/jobs/123'),
            row(title='TRICARE Data Architect',url='https://careers.example.org/careers/123'),
            row(title='Defense Health Agency analyst',text='Job description: support TRICARE. Minimum qualifications: experience. Employment type: full time.'),
            row(content_type='JobPosting'),
            row(title='Now hiring TRICARE analysts',text='Apply online to submit your resume.')]
        for sample in listings:
            self.assertEqual(quality.relevance(sample)['reason'],'job_posting')
            self.assertFalse(quality.relevance(sample)['retain'])
            with patch('ollama.Client') as client:
                self.assertFalse(quality.review_result(sample,sample.copy()))
            client.assert_not_called()
        for sample in (
            row(title='Defense Health Care: DOD Can Strengthen Tools to Support Civilian Personnel Hiring and Retention',url='https://www.gao.gov/products/gao-27-108107'),
            row(title='DHA workforce shortages affect access to care'),
            row(title='TRICARE enrollment guidance',text='Apply online for coverage during enrollment.'),
            row(title='TRICARE beneficiary news',url='https://posts.careerengine.us/p/article')):
            self.assertFalse(quality.job_posting_evidence(sample))
        for label in ('Indeed','HiringCafe','Hiring Cafe'):
            self.assertFalse(quality.relevance(row(url='https://ct.sendgrid.net/opaque',outlet=label))['retain'])

    def test_primary_extraction_excludes_surrounding_entity(self):
        html = '<nav>TRICARE news</nav><h1>City budget</h1><article><p>' + TEXT + '</p><aside>Defense Health Agency</aside><div class="related-stories">Military Health System</div></article>'
        result = quality.isolate_html(html)
        self.assertEqual(result['extraction_status'],'primary_article')
        self.assertFalse(quality.ENTITY.search(result['text']))
        self.assertEqual(result['title'],'City budget')
        blocked = quality.isolate_html('<h1>Access denied</h1><p>Automated bots are blocked.</p>')
        self.assertEqual(blocked['text'],'')

    def test_syndication_never_merges_on_topic_or_headline_alone(self):
        original = row()
        syndicated = row(url='https://yahoo.com/story',outlet='Yahoo')
        unrelated = row(text='An independent investigation of TRICARE claims and coverage. '*30,authors='Other Reporter')
        old = row(published='2025-12-18T10:00:00+00:00')
        self.assertTrue(quality.similarity(original,syndicated)[0])
        self.assertFalse(quality.similarity(original,unrelated)[0])
        self.assertFalse(quality.similarity(original,old)[0])
        report=quality.analyze([original,syndicated,unrelated])
        self.assertEqual(len(report['clusters']),2)
        self.assertEqual(len(report['records']),3)

    def test_previous_singletons_join_directly_matching_full_article(self):
        from tricare_presentation import publication_key
        words=TEXT.split()
        article=row(outlet='NPR',url='https://npr.org/full',published='2026-12-18T04:00:00+00:00',sentiment=0)
        clips=[row(title='TRICARE coverage segment '+str(i),authors='',outlet=station,media_type='radio',url='https://ct.sendgrid.net/'+str(i),text=' '.join(words[i*70:i*70+150]),published='2026-12-18T00:41:00+00:00',sentiment=0) for i,station in enumerate(('WAAA-FM','WBBB-FM','WCCC-FM'))]
        items=[article]+clips
        previous=dict(records=items,clusters=[dict(anchor_key=publication_key(item),story_id='old-'+str(i),representative_key=publication_key(item),representative=i,members=[i],display_sentiment=0) for i,item in enumerate(items)])
        with patch('ollama.Client') as client:
            result=quality.analyze(items,previous=previous)
        client.assert_not_called()
        self.assertEqual(len(result['clusters']),1)
        group=result['clusters'][0]
        self.assertEqual(group['story_id'],'old-0')
        self.assertEqual(set(group['members']),set(range(4)))
        self.assertEqual(result['records'][group['representative']]['outlet'],'NPR')
        self.assertEqual(group['first_published'],clips[0]['published'])
        again=quality.analyze(items,previous=result)
        self.assertEqual(again['clusters'][0]['story_id'],group['story_id'])
        self.assertEqual(set(again['clusters'][0]['members']),set(group['members']))
        # A full article arriving after clips must also absorb their prior singleton anchors.
        clips_previous=dict(records=clips,clusters=[dict(anchor_key=publication_key(item),story_id='clip-'+str(i),representative_key=publication_key(item),representative=i,members=[i],display_sentiment=0) for i,item in enumerate(clips)])
        self.assertEqual(len(quality.analyze(items,previous=clips_previous)['clusters']),1)

    def test_shared_clip_does_not_bridge_two_distinct_full_articles(self):
        shared=TEXT
        a=row(title='TRICARE report A',authors='Reporter A',url='https://a.test/story',text=shared+' '+('alpha bravo charlie delta '*200))
        b=row(title='TRICARE report B',authors='Reporter B',url='https://b.test/story',text=shared+' '+('echo foxtrot golf hotel '*200))
        clip=row(title='TRICARE quoted segment',authors='',outlet='WAAA-FM',media_type='radio',url='https://ct.sendgrid.net/clip',text=' '.join(TEXT.split()[:100]))
        result=quality.analyze([a,b,clip])
        self.assertEqual(len(result['clusters']),3)
        self.assertTrue(any(x.get('reason')=='multiple plausible anchors' for x in result['uncertain_matches']))

    def test_clips_and_rebroadcasts_remain_distinct_records(self):
        clips=[row(outlet='KABC-FM',published=t,text=' '.join(TEXT.split()[20:120])) for t in
               ('2026-12-18T10:00:00+00:00','2026-12-18T10:02:00+00:00','2026-12-18T12:00:00+00:00')]
        report=quality.analyze([row()]+clips)
        group=report['clusters'][0]
        self.assertEqual(group['broadcast_clips'],3)
        self.assertEqual(group['estimated_airings'],2)
        self.assertEqual(group['publication_copies'],1)

    def test_passive_links_cannot_enter_html_extraction(self):
        result=quality.extract_result('https://ct.sendgrid.net/opaque', '<article>DO NOT USE</article>',row(name='Critical Mention',text='Delivered text'))
        self.assertEqual(result['text'],'Delivered text')
        self.assertEqual(result['image'],'')

    def test_discoveries_and_exclusions_preserved_and_cache_reuses_sentiment(self):
        incoming=[row(name='Google Alerts – TRICARE'),row(name='Google Alerts – DHA'),row(url='https://rlxc.plan.io/x')]
        self.assertEqual(len(quality.preflight(incoming)),2)
        cache=quality.configured_cache()
        self.addCleanup(cache.close)
        self.assertEqual(cache.db.execute('SELECT COUNT(*) FROM records').fetchone()[0],3)
        self.assertEqual(cache.db.execute('SELECT COUNT(*) FROM sources').fetchone()[0],2)
        classifier=Mock(return_value=[-1])
        self.assertEqual(quality.cached_sentiment(row(),classifier),-1)
        self.assertEqual(quality.cached_sentiment(row(title='Edited title'),classifier),-1)
        self.assertEqual(classifier.call_count,1)
        quality.cached_sentiment(row(text=TEXT+' A meaningful change.'),classifier)
        self.assertEqual(classifier.call_count,2)

    def test_collection_bypasses_old_rejection_and_extracts_before_context(self):
        archive=self.root/'masterdata/tricare.csv'
        archive.parent.mkdir()
        rejects=self.root/'masterdata/rejects.csv'
        rejects.write_text('link,date\nhttps://publisher.test/story,2026-12-18\n')
        outputs=dict(archive=str(archive),rejects=str(rejects),sentiment=True)
        queue=UpdateQueue(self.root/'pending.json',outputs)
        source=dict(url='https://feed.test',tricare_quality=True,name='Google Alerts – DHA',mode='ready')
        with patch.object(updates.gf,'get_multi_feed',return_value=[row()]), patch.object(updates.gf,'filter_entries_by_link',side_effect=AssertionError('Legacy exclusion must not run')):
            updates._collect(queue,source)
        self.assertEqual(queue.state['items'][0]['stage'],'article')
        self.assertEqual(queue.state['items'][0]['row']['name'],'Google Alerts – DHA')
        with patch('aiFunc.tricare_sentiment_analysis',return_value=[0]):
            updates._articles(queue)
        self.assertEqual(queue.state['items'][0]['stage'],'done')

    def test_context_model_cannot_exclude_missing_text_and_failures_retain(self):
        cfg=dict(work_root=str(self.root),quality_pipeline=True,quality_context_llm=True)
        candidate=row(title='Unknown article',text='Access denied',description='Delivered military health evidence')
        client=Mock()
        client.generate.return_value={'response':json.dumps(dict(level='irrelevant',evidence='Delivered military health evidence'))}
        with patch.object(sources,'config',return_value=cfg),patch('ollama.Client',return_value=client):
            self.assertIsNone(quality.review_result(candidate,candidate.copy()))
        self.assertEqual(client.generate.call_count,0)

    def test_cached_acceptance_of_related_story_teaser_requires_review(self):
        candidate=row(title='Entegrity awarded Army evidence portal contract',text='TekSynap wins Defense Health Agency network contract. Event Spotlight. About Us.',description='Related DHA story',extraction_status='extraction_failed')
        key=quality.digest(json.dumps({k:candidate.get(k) for k in ('title','text','description','extraction_status')},sort_keys=True))
        cache=quality.configured_cache()
        cache.put('context',key,dict(level='substantive',retain=True,reason='context_model',evidence='TekSynap wins Defense Health Agency network contract.'))
        cache.close()
        with patch('ollama.Client') as client:
            self.assertIsNone(quality.review_result(candidate,candidate.copy()))
        client.assert_not_called()

    def test_uncertain_article_stays_queued_instead_of_being_published(self):
        candidate=row(title='Unknown article',text='Some unrelated text',description='Unclear subject')
        queue=UpdateQueue(self.root/'pending.json',dict(sentiment=True))
        queue.state['items']=[dict(row=candidate,result=candidate.copy(),stage='quality_review')]
        updates._articles(queue)
        self.assertEqual(queue.state['items'][0]['stage'],'quality_review')
        self.assertEqual(queue.pending,1)

    def test_extraction_keeps_delivered_headline_and_source_fallback(self):
        html='<h1>News</h1><article><p>'+TEXT+'</p></article>'
        result=quality.extract_result('https://publisher.test/a',html,row(outlet='',title='Specific delivered headline'))
        self.assertEqual(result['title'],'Specific delivered headline')
        self.assertEqual(result['outlet'],'publisher.test')

    def test_grouped_preview_requires_login_and_feature_flag_and_escapes_content(self):
        import os
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
        with patch.dict(os.environ,{'WCS_PERSISTENT_UPLOAD_FOLDER':str(self.root/'editorial')}):
            import app as application
        report=quality.analyze([row(title='<script>alert(1)</script>')])
        (self.root/'tricare.stories.json').write_text(json.dumps(report),encoding='utf-8')
        with patch.dict(application.app.config,{'SECRET_KEY':'test','TESTING':True,'TEMP_UPLOAD_FOLDER':str(self.root)}):
            client=application.app.test_client()
            self.assertEqual(client.get('/tricare/stories').status_code,302)
            with client.session_transaction() as session:
                session['logged_in']=True
            with patch.dict(os.environ,{'WCS_TRICARE_STORIES':'0'}):
                self.assertEqual(client.get('/tricare/stories').status_code,404)
            with patch.dict(os.environ,{'WCS_TRICARE_STORIES':'1'}):
                response=client.get('/tricare/stories')
                self.assertEqual(response.status_code,200)
                self.assertNotIn(b'<script>alert(1)</script>',response.data)

    def test_quality_observations_do_not_rewrite_publication_urls(self):
        rows=[row(url='https://first.test/a',link='https://first.test/a'), row(url='https://second.test/a',link='https://second.test/a')]
        source=dict(provenance=str(self.root/'state'),url='feed',tricare_quality=True)
        result=sources.record_sources(rows,source,'unused.csv',None)
        self.assertEqual([r['link'] for r in result],['https://first.test/a','https://second.test/a'])

    def test_deadline_after_extraction_cannot_export_before_quality_review(self):
        queue=UpdateQueue(self.root/'pending.json',dict(sentiment=True))
        queue.add([row(tricare_quality=True)],'ready')
        queue.state['items'][0]['stage']='article'
        with patch.object(updates,'should_pause',side_effect=[False,True,True]):
            updates._articles(queue)
        self.assertEqual(queue.state['items'][0]['stage'],'quality_review')
        with patch.object(updates,'should_pause',return_value=False),patch('aiFunc.tricare_sentiment_analysis',return_value=[0]):
            updates._articles(queue)
        self.assertEqual(queue.state['items'][0]['stage'],'done')


if __name__ == '__main__':
    unittest.main()
