import copy
import csv
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock,patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
sys.path.insert(0,str(ROOT))
from bs4 import BeautifulSoup
import tricare_quality as quality
from tricare_presentation import present,publication_key,rank,usable_link,display_link
from test_tricare_quality import row,TEXT


class PresentationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        with patch.dict(os.environ,{'WCS_PERSISTENT_UPLOAD_FOLDER':str(self.root/'editorial')}):
            import app
        self.app=app

    def test_publisher_labels_reconcile_without_tracking_resolution(self):
        for outlet in ('dvidshub.net','WWW.DVIDSHUB.NET','x.dvidshub.net','rlxc.plan.io','sub.rlxc.plan.io'):
            decision=quality.relevance(row(url='https://ct.sendgrid.net/opaque',outlet=outlet))
            self.assertFalse(decision['retain'])
            self.assertTrue(decision['evidence'].startswith('outlet:'))
        for outlet in ('dvidshub.net.example.org','DVIDS mentioned by a newspaper','rlxc.plan.io.evil.test'):
            self.assertTrue(quality.relevance(row(outlet=outlet))['retain'])

    def test_groups_and_children_sort_by_publication_time_without_ungrouping(self):
        newest=row(title='TRICARE newest',outlet='NPR',url='https://npr.org/new',text=TEXT,published='2026-12-19T13:00:00-05:00')
        copy_row=dict(newest,outlet='Yahoo News',url='https://yahoo.com/copy',published='2026-12-18T20:00:00+00:00')
        items=[row(title='TRICARE older',url='https://older.test/a',text='echo foxtrot golf hotel '*60,published='2026-12-18T22:00:00+00:00'),
               row(title='TRICARE unknown',url='https://unknown.test/a',text='india juliet kilo lima '*60,published='invalid'),
               row(title='TRICARE next',url='https://next.test/a',text='mike november oscar papa '*60,published='2026-12-19T17:30:00+00:00'),copy_row,newest]
        report=quality.analyze(items)
        self.assertEqual([report['records'][g['representative']]['title'] for g in report['clusters']],['TRICARE next','TRICARE older','TRICARE newest','TRICARE unknown'])
        group=next(g for g in report['clusters'] if len(g['members'])==2)
        self.assertEqual(group['first_published'],'2026-12-18T20:00:00+00:00')
        self.assertEqual(group['representative_published'],'2026-12-19T18:00:00+00:00')
        self.assertEqual(len(group['members']),2)
        self.assertEqual([c['published'] for c in group['children']],['2026-12-19T13:00:00-05:00','2026-12-18T20:00:00+00:00'])
        identities=[(g['story_id'],g['anchor_key'],g['representative_key'],set(g['members'])) for g in report['clusters']]
        present(report,previous=report)
        self.assertEqual([(g['story_id'],g['anchor_key'],g['representative_key'],set(g['members'])) for g in report['clusters']],identities)

    def test_first_publication_survives_representative_change_and_aging_copies(self):
        older=row(outlet='Yahoo News',url='https://yahoo.com/older',published='2026-12-18T09:00:00+00:00',sentiment=0)
        newer=row(outlet='NPR',url='https://npr.org/newer',published='2026-12-19T10:00:00+00:00',sentiment=1)
        first=quality.analyze([older,newer]);group=first['clusters'][0]
        self.assertEqual(group['first_published'],older['published'])
        self.assertEqual(first['records'][group['representative']]['outlet'],'NPR')
        identities=(group['story_id'],group['anchor_key'],set(group['members']))
        changed=copy.deepcopy(first)
        present(changed,previous=first,overrides={group['story_id']:publication_key(older)})
        self.assertEqual(changed['clusters'][0]['first_published'],older['published'])
        self.assertEqual((changed['clusters'][0]['story_id'],changed['clusters'][0]['anchor_key'],set(changed['clusters'][0]['members'])),identities)
        aged=copy.deepcopy(first);aged['clusters'][0]['members']=[1]
        present(aged,previous=first)
        self.assertEqual(aged['clusters'][0]['first_published'],older['published'])
        self.assertEqual(aged['clusters'][0]['representative_key'],publication_key(newer))

    def test_ranking_prefers_npr_and_publisher_family_without_origin_claim(self):
        items=[row(outlet='WXYZ-FM',url='https://ct.sendgrid.net/a',text=TEXT*2),row(outlet='NPR',url='https://npr.org/story'),row(outlet='Yahoo News',url='https://yahoo.com/story')]
        report=quality.analyze(items)
        group=max(report['clusters'],key=lambda g:len(g['members']))
        self.assertEqual(report['records'][group['representative']]['outlet'],'NPR')
        self.assertFalse(any(rank(i,[])[0] for i in items))
        self.assertGreater(rank(row(outlet='Military Times'),__import__('tricare_presentation').priorities()),rank(row(outlet='Yahoo News'),__import__('tricare_presentation').priorities()))

    def test_verified_origin_and_dma_are_evidence_based(self):
        verified=row(verified_origin=dict(verified=True,domain='publisher.test',evidence='Explicit publisher metadata'))
        self.assertGreater(rank(verified,[]),rank(row(),[]))
        self.assertFalse(rank(row(verified_origin=dict(verified=True,domain='other.test',evidence='Mismatch')),[])[0])
        self.assertGreater(rank(row(market='City DMA: 2'),[]),rank(row(market='Town DMA: 147'),[]))
        self.assertEqual(rank(row(market='USA'),[]),rank(row(market='Unknown'),[]))

    def test_time_only_airing_metadata_cannot_replace_normalized_publication_time(self):
        sample=row(content_start='9:44 PM EST',published='2026-12-18T02:44:00+00:00')
        self.assertEqual(quality.timestamp(sample).isoformat(),'2026-12-18T02:44:00+00:00')
        self.assertIsNone(quality.timestamp(row(published='',content_start='9:44 PM EST')))

    def test_anchor_and_equal_rank_representative_do_not_move_on_new_copies(self):
        original=row(sentiment=-1)
        first=quality.analyze([original])
        new=row(url='https://another.test/story',published='2026-12-18T09:00:00+00:00',sentiment=0)
        second=quality.analyze([new,original],previous=first)
        a,b=first['clusters'][0],second['clusters'][0]
        self.assertEqual(a['anchor_key'],b['anchor_key'])
        self.assertEqual(a['story_id'],b['story_id'])
        self.assertEqual(a['representative_key'],b['representative_key'])

    def test_manual_selection_does_not_change_anchor_or_rewrite_record_scores(self):
        items=[row(sentiment=-1),row(url='https://other.test/story',sentiment=0)]
        first=quality.analyze(items)
        key=first['clusters'][0]['story_id']
        second=quality.analyze(items,previous=first,overrides={key:publication_key(items[1])})
        group=second['clusters'][0]
        self.assertEqual(group['representative'],1)
        self.assertEqual(group['anchor_key'],first['clusters'][0]['anchor_key'])
        self.assertEqual(group['display_sentiment'],0)
        self.assertEqual([r['sentiment'] for r in second['records']],[-1,0])

    def test_only_new_canonical_content_invokes_sentiment(self):
        items=[row(sentiment=''),row(url='https://other.test/story',sentiment='')]
        first=quality.analyze(items)
        classify=Mock(return_value=-1)
        present(first,classifier=classify)
        self.assertEqual(classify.call_count,1)
        second=quality.analyze(items,previous=first)
        present(second,previous=first,classifier=classify)
        self.assertEqual(classify.call_count,1)
        group=second['clusters'][0]
        present(second,previous=first,overrides={group['story_id']:publication_key(items[1])},classifier=classify)
        self.assertEqual(classify.call_count,1)
        self.assertEqual(second['clusters'][0]['display_sentiment'],-1)

    def test_unverified_and_opaque_links_are_not_displayed(self):
        self.assertEqual(usable_link(row(url='https://ct.sendgrid.net/token')),'')
        self.assertEqual(usable_link(row(url='https://publisher.test/a',error='Y')),'')
        self.assertEqual(usable_link(row(url='javascript:alert(1)')),'')
        self.assertEqual(usable_link(row()),'https://publisher.test/story')

    def test_manual_links_and_missing_publisher_preserve_production_behavior(self):
        tracker='https://ct.sendgrid.net/token'
        self.assertEqual(display_link(row(url=tracker)),tracker)
        self.assertEqual(display_link(row(url='https://publisher.test/blocked',error='Y')),'https://publisher.test/blocked')
        self.assertEqual(display_link(row(url='javascript:alert(1)')),'')
        self.assertEqual(display_link(row(url='https://user:password@publisher.test/a')),'')
        report=quality.analyze([row(outlet='')])
        self.assertEqual(report['records'][0]['normalized_outlet'],'publisher.test')

    def test_incomplete_sentiment_export_preserves_last_complete_sidecar(self):
        import tricare_sources
        sample=row(sentiment='')
        csv_path=self.root/'tricare.csv'
        with csv_path.open('w',newline='',encoding='utf-8') as stream:
            writer=csv.DictWriter(stream,fieldnames=list(sample));writer.writeheader();writer.writerow(sample)
        sidecar=self.root/'tricare.stories.json'
        previous=json.dumps(dict(records=[],clusters=[]))
        sidecar.write_text(previous,encoding='utf-8')
        with patch.object(tricare_sources,'config',return_value=dict(work_root=str(self.root))),patch('resumable_updates.should_pause',return_value=True),patch('aiFunc.tricare_sentiment_analysis') as classify:
            quality.export_stories(csv_path,csv_path)
        classify.assert_not_called()
        self.assertEqual(sidecar.read_text(encoding='utf-8'),previous)

    def test_export_holds_saved_uncertain_records_out_of_published_groups(self):
        import tricare_sources
        good=row(sentiment=0,description='TRICARE coverage',extraction_status='primary_article')
        held=row(title='Teleflex transaction',url='https://other.test/deal',link='https://other.test/deal',text='Unrelated company transaction details only',description='A transaction',sentiment='',extraction_status='extraction_failed')
        csv_path=self.root/'tricare.csv'
        with csv_path.open('w',newline='',encoding='utf-8') as stream:
            writer=csv.DictWriter(stream,fieldnames=list(good));writer.writeheader();writer.writerows([good,held])
        with patch.object(tricare_sources,'config',return_value=dict(work_root=str(self.root))):
            cache=quality.configured_cache()
            cache.observe(held,dict(level='insufficient_evidence',retain=True));cache.close()
            with patch('aiFunc.tricare_sentiment_analysis') as classify:
                quality.export_stories(csv_path,csv_path)
            classify.assert_not_called()
        report=json.loads((self.root/'tricare.stories.json').read_text(encoding='utf-8'))
        self.assertEqual(len(report['records']),2)
        self.assertEqual(len(report['clusters']),1)
        self.assertEqual(report['records'][report['clusters'][0]['representative']]['title'],good['title'])

    def test_failed_extraction_preserves_the_alert_headline(self):
        import tricare_sources
        with patch.object(tricare_sources,'config',return_value=dict(work_root=str(self.root))):
            result=quality.extract_result('https://publisher.test/a','<h1>Hmmm cannot reach this page</h1>',row(title='Important TRICARE headline'))
            self.assertEqual(result['title'],'Important TRICARE headline')

    def test_legacy_csv_keeps_metadata_in_private_sidecar(self):
        import tricare_sources
        from getFunc import process_csv
        for folder in ('masterdata','data','uploads'):(self.root/folder).mkdir()
        item=row(extraction_status='primary_article',sentiment=-1,firstEyes='2026-12-18T10:00:00',description='TRICARE coverage',image='')
        with patch.object(tricare_sources,'config',return_value=dict(work_root=str(self.root),quality_pipeline=True)):
            quality.preflight([item])
            process_csv(str(self.root/'masterdata/tricare.csv'),[item],str(self.root/'data/tricare.csv'),str(self.root/'uploads/tricare.csv'),dayNumber=365,raise_errors=True)
            quality.export_stories(self.root/'data/tricare.csv',self.root/'uploads/tricare.csv')
        report=json.loads((self.root/'uploads/tricare.stories.json').read_text(encoding='utf-8'))
        self.assertEqual(report['records'][0]['extraction_status'],'primary_article')
        with (self.root/'uploads/tricare.csv').open(encoding='utf-8-sig',newline='') as stream:
            self.assertEqual(len(next(csv.reader(stream))),17)

    def test_provider_promotions_with_long_insurance_lists_and_admissions_calls(self):
        from tricare_screening import deterministic
        dental=row(title='Bishop Family Dental Offers Family and Same-Day Dental Care',text='Bishop Family Dental accepts '+('insurance plans, '*20)+'TRICARE. Patients can request an appointment online.')
        recovery=row(title='Ritual Recovery Offers Virtual Addiction Treatment',text='Virtual care is in network with Blue Cross, Aetna and Tricare. Call the admissions line to check insurance.')
        for sample in (dental,recovery):
            self.assertEqual(deterministic(sample)[0],'provider_marketing')
            self.assertFalse(quality.relevance(sample)['retain'])
            self.assertFalse(quality.review_result(sample,sample.copy()))
        substantive=dict(recovery,title='TRICARE eligibility changes next month',text='TRICARE eligibility changes next month. Independent benefit guidance includes an admissions line.')
        self.assertIsNone(deterministic(substantive))

    def test_download_matches_live_representatives_scores_and_editorial_choices(self):
        import io
        items=[row(sentiment=-1,description='Coverage'),row(url='https://other.test/story',sentiment=1,description='Another copy')]
        report=quality.analyze(items)
        self.assertEqual(len(report['clusters']),1)
        group=report['clusters'][0]
        group['display_sentiment']=0
        report['records'][group['representative']]['sentiment']=''
        report['records'].extend([row(title='Bishop Family Dental Offers Family and Same-Day Dental Care in Salt Lake City',url='https://excluded.test/dental'),row(title='Ritual Recovery Offers Virtual Addiction Treatment to Adults Across North Carolina',url='https://excluded.test/recovery')])
        sidecar=self.root/'tricare.stories.json'
        sidecar.write_text(json.dumps(report),encoding='utf-8')
        raw_path=self.root/'tricare.csv'
        with raw_path.open('w',newline='',encoding='utf-8') as stream:
            writer=csv.DictWriter(stream,fieldnames=['title','url','sentiment'],extrasaction='ignore');writer.writeheader();writer.writerows(report['records'])
        original=raw_path.read_bytes()
        (self.root/'saf.csv').write_bytes(b'other client unchanged')
        with patch.dict(self.app.app.config,{'SECRET_KEY':'test','TESTING':True,'TEMP_UPLOAD_FOLDER':str(self.root),'PERSISTENT_UPLOAD_FOLDER':str(self.root)}),patch.dict(os.environ,{'WCS_TRICARE_STORIES':'1'}):
            client=self.app.app.test_client()
            with client.session_transaction() as session:session['logged_in']=True
            def check(expected_score):
                soup=BeautifulSoup(client.get('/live_view/tricare.csv').data,'html.parser')
                for route in ('/download/tricare.csv','/uploads/tricare.csv'):
                    response=client.get(route)
                    downloaded=list(csv.DictReader(io.StringIO(response.data.decode('utf-8-sig'))))
                    self.assertEqual(len(downloaded),len(soup.select('article.preview-card')))
                    self.assertEqual(len(downloaded),1)
                    self.assertEqual(downloaded[0]['title'],soup.select_one('article h3').text)
                    self.assertEqual(downloaded[0]['url'],soup.select_one('article h3 a')['href'])
                    self.assertEqual(float(downloaded[0]['sentiment']),expected_score)
                    self.assertEqual(downloaded[0]['published'],soup.select_one('article')['data-published'])
                    self.assertEqual(len(downloaded[0]),17)
                    self.assertNotIn(b'Bishop Family Dental',response.data)
                    self.assertNotIn(b'Ritual Recovery',response.data)
            check(0)
            alternate=next(c for c in group['children'] if c['key']!=group['representative_key'])
            with client.session_transaction() as session:token=session['tricare_csrf']
            self.assertEqual(client.post('/tricare/representative',json=dict(story_id=group['story_id'],representative=alternate['key']),headers={'X-CSRF-Token':token}).status_code,200)
            expected=next(r['sentiment'] for r in report['records'] if publication_key(r)==alternate['key'])
            check(float(expected))
            with client.get('/download/saf.csv') as response:
                self.assertEqual(response.data,b'other client unchanged')
            with patch.dict(os.environ,{'WCS_TRICARE_STORIES':'0'}):
                with client.get('/download/tricare.csv') as response:
                    self.assertEqual(response.data,original)
                with client.get('/uploads/tricare.csv') as response:
                    self.assertEqual(response.data,original)
            report['clusters']=[];sidecar.write_text(json.dumps(report),encoding='utf-8')
            self.assertEqual(list(csv.DictReader(io.StringIO(client.get('/download/tricare.csv').data.decode('utf-8-sig')))),[])
        self.assertEqual(raw_path.read_bytes(),original)

    def test_existing_clips_and_selection_routes_group_with_minimal_children(self):
        items=[row(sentiment=-1),row(url='javascript:PRIVATE',outlet='Another publisher',text=TEXT+' CHILD_SECRET_TEXT',sentiment=1)]
        report=quality.analyze(items)
        (self.root/'tricare.stories.json').write_text(json.dumps(report),encoding='utf-8')
        with (self.root/'tricareview.csv').open('w',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=['url','category','categoryorder','articleorder'])
            writer.writeheader();writer.writerow(dict(url=items[1]['url'],category='Existing editorial category',categoryorder=1,articleorder=1))
        with patch.dict(self.app.app.config,{'SECRET_KEY':'test','TESTING':True,'TEMP_UPLOAD_FOLDER':str(self.root),'PERSISTENT_UPLOAD_FOLDER':str(self.root)}),patch.dict(os.environ,{'WCS_TRICARE_STORIES':'1'}):
            client=self.app.app.test_client()
            with client.session_transaction() as session: session['logged_in']=True
            html=client.get('/live_view/tricare.csv').data
            soup=BeautifulSoup(html,'html.parser')
            self.assertEqual(len(soup.select('article.preview-card')),1)
            self.assertEqual(len(soup.select('.preview-content .preview-text h3')),1)
            self.assertEqual(len(soup.select('.name-tag.sentiment-negative')),1)
            self.assertTrue(soup.select('#localDate'))
            self.assertTrue(soup.select('#storyStats'))
            self.assertEqual(len(soup.select('.nav-header a')),2)
            self.assertEqual(len(soup.select('tbody tr')),2)
            self.assertNotIn(b'CHILD_SECRET_TEXT',html)
            self.assertNotIn(b'PRIVATE',html)
            self.assertEqual(len(soup.select('.tag')),1)
            for option in ('cards','links'):
                clip_html=client.get('/view/tricare.csv/'+option).text
                self.assertIn('Existing editorial category',clip_html)
                self.assertNotIn('<details',clip_html)
                self.assertNotIn('CHILD_SECRET_TEXT',clip_html)
                self.assertNotIn('PRIVATE',clip_html)
                import re
                rows=json.loads(re.search(r'analyze\(null, (.*)\);',clip_html)[1])
                self.assertEqual(len(rows),1)
                self.assertEqual(rows[0]['title'],report['records'][report['clusters'][0]['representative']]['title'])
                self.assertNotIn('text',rows[0])
            self.assertTrue(soup.select('.tag.sentiment-negative'))
            group=report['clusters'][0]
            body=dict(story_id=group['story_id'],representative=publication_key(items[1]))
            self.assertEqual(client.post('/tricare/representative',json=body).status_code,403)
            with client.session_transaction() as session: token=session['tricare_csrf']
            self.assertEqual(client.post('/tricare/representative',json=body,headers={'X-CSRF-Token':token}).status_code,200)
            self.assertEqual(json.loads((self.root/'tricare.representatives.json').read_text())[group['story_id']],body['representative'])
            self.assertEqual(client.post('/tricare/representative',json=dict(story_id=group['story_id'],representative='outside'),headers={'X-CSRF-Token':token}).status_code,400)
            with patch.dict(os.environ):
                os.environ.pop('WCS_TRICARE_STORIES',None)
                self.assertIn(b'data-story=',client.get('/live_view/tricare.csv').data)
                self.assertIn(b'analyze(null, [',client.get('/view/tricare.csv/links').data)
                self.assertIn(b'analyze(null, [',client.get('/view/tricare.csv/cards').data)
            with patch.dict(os.environ,{'WCS_TRICARE_STORIES':'0'}):
                self.assertNotIn(b'data-story=',client.get('/live_view/tricare.csv').data)


if __name__=='__main__':unittest.main()
