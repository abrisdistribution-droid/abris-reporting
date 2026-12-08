"""Regression checks for the 1–24 November QA; synthetic data only."""
import csv,io,json,re,tempfile,unittest
from pathlib import Path
from marketing import report,classify,export_csv,print_report
from model import Store

class FinalMarketingQA(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.store=Store(Path(self.tmp.name)/'qa.sqlite3')
  with self.store.db() as db:db.execute('DELETE FROM campaigns')
  for cid,at in [(901,'2026-10-31T18:59:59Z'),(902,'2026-10-31T19:00:00Z'),(903,'2026-11-24T18:59:59Z'),(904,'2026-11-24T19:00:00Z'),(905,'2026-11-01T00:00:00+05:00')]:
   self.store.save_campaigns([dict(id=cid,subject='Synthetic '+str(cid),start_time=at,status='completed',list_id=999999)])
   self.store.save_stats(cid,dict(sent=cid,delivered=cid-2,read_unique=cid-10,clicked_unique=10,unsubscribed=1,spam=0))
  classify(self.store,dict(key='api:902',values=dict(test_status='working')))
  classify(self.store,dict(key='api:903',values=dict(test_status='test')))
 def tearDown(self):self.tmp.cleanup()
 def data(self,mode='all',**filters):
  return report(self.store,dict(period='custom',**{'from':'2026-11-01','to':'2026-11-24'},tests=mode,**filters),now='2026-11-24T12:00:00+00:00')
 def test_utc_plus_five_inclusive_date_boundaries_and_offsets(self):
  self.assertEqual({r['id'] for r in self.data()['rows']},{'902','903','905'})
 def test_modes_partition_without_promoting_unclassified(self):
  ids=lambda mode:{r['id'] for r in self.data(mode)['rows']}
  self.assertEqual(ids('working'),{'902'});self.assertEqual(ids('test'),{'903'})
  self.assertEqual(ids('unclassified'),{'905'});self.assertEqual(ids('without'),{'902','905'})
  self.assertEqual(ids('all'),ids('without')|ids('test'))
 def test_kpi_sums_weighted_rates_and_daily_reconciliation(self):
  for mode in ['all','working','test','without','unclassified']:
   d=self.data(mode);s=d['summary']
   for k in ['sent','delivered','opened','clicked','unsubscribed','spam']:
    self.assertEqual(s[k],sum(r[k] for r in d['rows'] if r['test_status']!='test') if s['launches'] else None)
    self.assertEqual(s[k],sum(day['metrics'][k] for day in d['activity']) if s['launches'] else None)
   if s['delivered']:self.assertAlmostEqual(s['rates']['open_rate']['value'],s['opened']/s['delivered']*100)
   if s['delivered']:self.assertAlmostEqual(s['rates']['ctr']['value'],s['clicked']/s['delivered']*100)
 def test_repeated_sync_does_not_duplicate_api_ids(self):
  self.store.save_campaigns([dict(id=902,subject='Synthetic 902 corrected',start_time='2026-10-31T19:00:00Z',status='completed',list_id=999999)])
  d=self.data();self.assertEqual(len(d['rows']),3);self.assertEqual(len({r['id'] for r in d['rows']}),3)
  self.assertEqual(d['summary']['launches'],2)
 def test_exports_match_modes_filters_ids_values_and_local_clock(self):
  for mode in ['all','without','working','test','unclassified']:
   d=self.data(mode);rows=list(csv.reader(io.StringIO(export_csv(d).decode('utf-8-sig')),delimiter=';'))
   facts=[r for r in rows if r and r[0]=='Период API']
   self.assertEqual([r[1] for r in facts],[r['key'] for r in d['rows']])
   for fact,r in zip(facts,d['rows']):
    self.assertEqual(int(fact[11]),r['sent']);self.assertEqual(int(fact[12]),r['delivered'])
   html=print_report(d).decode('utf8');table=html.split('<h2>Обычные запуски выбранного периода</h2>')[1].split('</tbody>')[0]
   self.assertEqual(re.findall(r'<td>(api:\d+)</td>',table),[r['key'] for r in d['rows']])
   header_count=table.count('<th>')
   for tr in re.findall(r'<tr>(.*?)</tr>',table,re.S):
    if '<td>' in tr:self.assertEqual(tr.count('<td>'),header_count)
   self.assertIn('Отправка UTC+5',html);self.assertIn('CTR %',table)
   if mode in ('all','working','without'):self.assertIn('01.11.2026, 00:00',html)
   self.assertIn('вне KPI периода',html);self.assertIn('class="registration-totals"',html);self.assertNotIn('<aside>',html)
 def test_registration_totals_are_not_period_kpis_or_test_mode_counts(self):
  with self.store.db() as db:
   self.store.upsert_event(db,dict(id='synthetic-registration',title='Synthetic event',vendor='Synthetic',dates=['2026-10-01'],registration_lists=[265],scenario_ids=[],campaign_ids=[],metadata_source='test_fixture'))
   db.execute('INSERT INTO event_schedules(event_id,manual) VALUES(?,?)',('synthetic-registration',json.dumps(dict(dates=['2026-10-01'],format='online'))))
  self.store.replace_contacts(265,[dict(email='qa@example.org',email_list_ids='265',email_subscribe_times='2026-10-01 10:00:00')])
  for mode in ['all','working','test','without']:
   d=self.data(mode);self.assertEqual(d['registration_summary']['total'],1)
   self.assertEqual(d['registration_summary']['unique'],1);self.assertNotIn('registrations',d['summary'])
 def test_reviewed_types_do_not_overwrite_owner_classification_or_relations(self):
  self.store.save_campaigns([dict(id=328771952,subject='Мониторы HP на складе ABRIS',start_time='2026-11-18 10:00:00',status='completed',list_id=999999)])
  row=lambda:next(r for r in self.data()['rows'] if r['id']=='328771952')
  self.assertEqual(row()['communication_type'],'product')
  classify(self.store,dict(key='api:328771952',values=dict(communication_type='service',event_ids=[])))
  self.assertEqual(row()['communication_type'],'service');self.assertEqual(row()['event_ids'],[])

if __name__=='__main__':unittest.main()
