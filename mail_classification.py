"""Shared test classification. Recipient count alone is never evidence."""
import json,re
from pathlib import Path
PATTERN=re.compile(r'(?<!\w)(?:test(?:ing|test)?|тест(?:овая|овый|овое|овые|ирование|овый)?)(?!\w)',re.I)
def config():
    path=Path(__file__).with_name('test_audiences.json')
    return json.loads(path.read_text()) if path.exists() else {'confirmed_list_ids':['250'],'test_emails':[]}
def context(db):
    return dict(lists={str(r['id']):r['title'] for r in db.execute('SELECT id,title FROM lists')},
        evidence=json.loads(Path(__file__).with_name('test_recipient_evidence.json').read_text()) if Path(__file__).with_name('test_recipient_evidence.json').exists() else {},
        manual={r['source_key']:json.loads(r['payload']) for r in db.execute('SELECT * FROM mail_classifications')},config=config())
def classify(metadata,ctx=None,key=None,title='',scenario=''):
    ctx=ctx or {'lists':{},'manual':{},'config':config()}
    key=key or 'api:'+str(metadata.get('id',''))
    override=ctx['manual'].get(key,{}).get('test_status')
    if override in ('test','working','unclassified'):return override,'Ручная отметка'
    lid=str(metadata.get('list_id',''));cfg=ctx['config']
    audiences={str(v.get('list_id')) for v in (metadata.get('subscriber_settings') or []) if isinstance(v,dict) and v.get('list_id') is not None} or ({lid} if lid else set())
    if audiences and all(v in cfg['confirmed_list_ids'] or PATTERN.search(ctx['lists'].get(v,'')) for v in audiences):return 'test','Подтверждённая тестовая аудитория Selzy: '+', '.join(sorted(audiences))
    evidence=ctx.get('evidence',{}).get(key,{})
    if evidence.get('complete') and (evidence.get('all_confirmed_test') or evidence.get('audience_hash') in cfg.get('reviewed_audience_hashes',[])):return 'test','Все получатели подтверждены отчётом доставки как тестовые адреса Еркина'
    if PATTERN.search(' '.join([str(metadata.get('subject') or title),scenario])):
        return 'test','Явная тестовая пометка в названии письма, сценария или списка'
    # Only an explicit, complete audience of confirmed test addresses qualifies.
    recipients=metadata.get('recipient_emails')
    known={str(v).strip().casefold() for v in cfg.get('test_emails',[])}
    if isinstance(recipients,list) and recipients and metadata.get('recipients_complete') is True:
        actual={str(v).strip().casefold() for v in recipients}
        if actual and actual<=known:return 'test','Все фактические получатели — подтверждённые тестовые адреса'
    return 'unclassified','Тестовые признаки не найдены; назначение не подтверждено вручную'
def excluded(metadata,ctx=None,key=None,**kw):return classify(metadata,ctx,key,**kw)[0]=='test'
