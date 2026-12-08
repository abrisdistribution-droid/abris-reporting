"""End-to-end WSGI contracts on a disposable synthetic database."""
import os,tempfile,unittest,io,json,gzip
_temp=tempfile.TemporaryDirectory()
os.environ.update(DATA_DIR=_temp.name,NO_AUTOSYNC='1',ALLOW_HTTP_LOCAL='1')
import app
class HttpQA(unittest.TestCase):
 def setUp(self):
  app.store.save_campaigns([dict(id=991,subject='QA real',list_id=999,start_time='2026-12-01T10:00:00Z',status='completed'),dict(id=992,subject='TEST QA',list_id=999,start_time='2026-12-01T11:00:00Z',status='completed')])
  for cid in [991,992]:app.store.save_stats(cid,dict(sent=10,delivered=9,read_unique=4,clicked_unique=2,unsubscribed=1,spam=0))
  self.cookie=app.new_session('admin')[1].split(';')[0]
  with app.store.db() as db:self.csrf=db.execute('select csrf from sessions order by expires_at desc limit 1').fetchone()[0]
 def request(self,path,query='',body=None,cookie=None,csrf=None,gz=False):
  payload=json.dumps(body).encode() if body else b'';env=dict(PATH_INFO=path,REQUEST_METHOD='POST' if body else 'GET',QUERY_STRING=query,HTTP_COOKIE=self.cookie if cookie is None else cookie,HTTP_X_CSRF_TOKEN=csrf or '',HTTP_HOST='localhost',CONTENT_TYPE='application/json',CONTENT_LENGTH=str(len(payload)),HTTP_ACCEPT_ENCODING='gzip' if gz else '',**{'wsgi.input':io.BytesIO(payload)})
  result={}
  def start(status,headers):result.update(status=int(status.split()[0]),headers=dict(headers))
  raw=b''.join(app.application(env,start));result['body']=gzip.decompress(raw) if result['headers'].get('Content-Encoding')=='gzip' else raw
  return result
 def test_read_export_gzip_and_filter_contract(self):
  q='period=custom&from=2026-12-01&to=2026-12-08'
  r=self.request('/api/marketing',q,gz=True);self.assertEqual(r['status'],200);d=json.loads(r['body']);self.assertEqual([v['id'] for v in d['rows']],['991']);self.assertEqual(d['summary']['sent'],10);self.assertEqual(r['headers'].get('Content-Encoding'),'gzip')
  d=json.loads(self.request('/api/marketing',q+'&tests=all')['body']);self.assertEqual(len(d['rows']),2);self.assertEqual(d['summary']['sent'],10)
  d=json.loads(self.request('/api/marketing',q+'&tests=test')['body']);self.assertEqual([v['id'] for v in d['rows']],['992']);self.assertEqual(d['summary']['launches'],0)
  self.assertIn(b'api:991',self.request('/api/marketing.csv',q)['body']);self.assertNotIn(b'api:992',self.request('/api/marketing.csv',q)['body'])
  self.assertEqual(self.request('/api/marketing',q+'&tests=bad')['status'],400)
 def test_manual_toggle_access_and_persistence(self):
  body={'key':'api:991','values':{'test_status':'test'}}
  self.assertEqual(self.request('/api/admin/mail-classification',body=body)['status'],403)
  self.assertEqual(self.request('/api/admin/mail-classification',body=body,csrf=self.csrf)['status'],200)
  with app.store.db() as db:self.assertEqual(json.loads(db.execute('select payload from mail_classifications where source_key=?',('api:991',)).fetchone()[0])['test_status'],'test')
  body['values']['test_status']='working';self.assertEqual(self.request('/api/admin/mail-classification',body=body,csrf=self.csrf)['status'],200)
  self.assertEqual(self.request('/api/marketing',cookie='')['status'],401)
