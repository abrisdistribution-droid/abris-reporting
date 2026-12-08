import unittest,json
from mail_classification import classify
from marketing import measures
from test_marketing_qa import FinalMarketingQA
class EvidenceTests(unittest.TestCase):
 def setUp(self):self.ctx={'config':{'confirmed_list_ids':['250'],'test_emails':['qa@example.org']},'lists':{'250':'тест Еркин почты','900':'Клиенты'},'manual':{},'evidence':{}}
 def test_explicit_evidence_and_small_real_audience(self):
  self.assertEqual(classify({'subject':'Новости','sent':1},self.ctx)[0],'unclassified')
  self.assertEqual(classify({'subject':'TEST: Новости'},self.ctx)[0],'test')
  self.assertEqual(classify({'subject':'Contest winners'},self.ctx)[0],'unclassified')
  self.assertEqual(classify({'list_id':250},self.ctx)[0],'test')
  self.assertEqual(classify({'list_id':250,'subscriber_settings':[{'list_id':250},{'list_id':900}]},self.ctx)[0],'unclassified')
 def test_complete_recipient_evidence_and_mixed_audience(self):
  self.assertEqual(classify({'recipient_emails':['QA@example.org'],'recipients_complete':True},self.ctx)[0],'test')
  self.assertEqual(classify({'recipient_emails':['qa@example.org','real@example.org'],'recipients_complete':True},self.ctx)[0],'unclassified')
  self.assertEqual(classify({'recipient_emails':['qa@example.org']},self.ctx)[0],'unclassified')
 def test_manual_real_overrides_automatic_test(self):
  self.ctx['manual']['api:1']={'test_status':'working'}
  self.assertEqual(classify({'id':1,'list_id':250},self.ctx)[0],'working')
 def test_weighted_rates_zero_missing_and_bounces(self):
  rows=[dict(sent=100,delivered=90,opened=45,clicked=9,unsubscribed=2,spam=1,bounced=10),dict(sent=10,delivered=10,opened=10,clicked=5,unsubscribed=0,spam=0,bounced=0)]
  d=measures(rows)
  for k,v in [('delivery_rate',100/110*100),('open_rate',55),('ctr',14),('unsubscribe_rate',2),('spam_rate',1),('bounce_rate',10/110*100)]:self.assertAlmostEqual(d['rates'][k]['value'],v)
  rows[1]['bounced']=None;d=measures(rows);self.assertTrue(d['rates']['bounce_rate']['partial']);self.assertIsNone(d['bounce_rate'])
  self.assertIsNone(measures([{'sent':0,'delivered':0}])['rates']['delivery_rate']['value'])
class PersistenceTests(FinalMarketingQA):
 def test_override_survives_sync_restart_and_cache(self):
  from marketing import classify,report
  from model import Store
  classify(self.store,{'key':'api:902','values':{'test_status':'test'}})
  self.assertNotIn('902',{r['id'] for r in self.data('without')['rows']})
  self.store.save_campaigns([{'id':902,'subject':'New subject','list_id':250,'status':'completed','start_time':'2026-11-02T10:00:00Z'}])
  self.store=Store(self.store.path)
  self.assertIn('902',{r['id'] for r in self.data('test')['rows']})
  classify(self.store,{'key':'api:902','values':{'test_status':'working'}})
  self.assertIn('902',{r['id'] for r in self.data('without')['rows']})
  with self.store.db() as db:
   ctx=__import__('mail_classification').context(db)
   self.assertFalse(__import__('mail_classification').excluded({'id':902,'list_id':250},ctx))

class DeliveryTests(unittest.TestCase):
 def test_pending_unknown_and_skips_are_not_bounces(self):
  from model import Store
  import tempfile
  from pathlib import Path
  with tempfile.TemporaryDirectory() as tmp:
   store=Store(Path(tmp)/'test.db')
   with store.db() as db:
    def fields(counts,sent):
     db.execute('INSERT OR REPLACE INTO delivery_summaries VALUES(?,?,?)',(1,json.dumps(dict(status_counts=counts,recipients=sum(counts.values()))),'2026-12-08'))
     return store.delivery_fields(db,1,sent)
    self.assertEqual(fields({'ok_delivered':80,'err_user_unknown':5,'err_mailbox_full':5,'err_internal':5,'skip_dup_unreachable':5},100)['bounced'],10)
    self.assertIsNone(fields({'ok_delivered':90,'ok_sent':10},100)['bounced'])
    self.assertIsNone(fields({'ok_delivered':90,'new_unknown_status':10},100)['bounced'])
    self.assertIsNone(fields({'ok_delivered':90},100)['bounced'])
