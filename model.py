"""Persistent event reporting model, explicit source provenance and per-event identities."""
import csv, hashlib, io, json, re, sqlite3, threading, os
from pathlib import Path
from datetime import datetime, timezone, timedelta
from contextlib import contextmanager
from integration import utcnow, IntegrationError
from operations import Operations
from landings import Landings, REGISTRATION_MARKER, landing_order, name_key, registration_keys, registration_title
EVENT_TIMEZONE = timezone(timedelta(hours=5))
REPORTING_START = '2026-10-01'

def event_phase(dates, today=None):
    """Partition events by their last confirmed date in the report timezone."""
    if not dates:
        return 'undated'
    today = today or datetime.now(EVENT_TIMEZONE).date().isoformat()
    return 'past' if max(dates) < today else 'upcoming'

ROOT=Path(__file__).parent
MISSING_LIST='Список отсутствует в текущем getLists'
COUNTRIES={'казахстан':'Казахстан','kazakhstan':'Казахстан','kz':'Казахстан','кыргызстан':'Кыргызстан','киргизия':'Кыргызстан','kyrgyzstan':'Кыргызстан','kg':'Кыргызстан','узбекистан':'Узбекистан','uzbekistan':'Узбекистан','uz':'Узбекистан','азербайджан':'Азербайджан','azerbaijan':'Азербайджан','az':'Азербайджан','туркменистан':'Туркменистан','turkmenistan':'Туркменистан','tm':'Туркменистан','таджикистан':'Таджикистан','tajikistan':'Таджикистан','tj':'Таджикистан','грузия':'Грузия','georgia':'Грузия','ge':'Грузия','армения':'Армения','armenia':'Армения','am':'Армения'}
def clean(v):return str(v or '').strip()
def email_key(v):return clean(v).casefold()

from mail_classification import excluded as excluded_test_campaign, context as test_context

def vendor_of(title):
    for pattern,name in [(r'forti','Fortinet'),(r'lenovo','Lenovo'),(r'ibm','IBM'),(r'cisco|ccna','Cisco'),(r'hpe|aruba|morpheus','HPE'),(r'huawei','Huawei'),(r'xfusion','xFusion')]:
        if re.search(pattern,title,re.I):return name
    return 'Не указан'
def date_utc(value):
    if not value:return None
    try:
        d=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        if d.tzinfo is None:d=d.replace(tzinfo=timezone.utc)
        return d.astimezone(timezone.utc).isoformat(timespec='seconds')
    except ValueError:return None
def date_local(value):
    d=date_utc(value)
    return (datetime.fromisoformat(d)+timedelta(hours=5)).date().isoformat() if d else None

def normalize_contact(row,list_id,now):
    email=email_key(row.get('email'))
    if not email or '@' not in email:raise IntegrationError('Невалидный email в экспорте; прежние данные списка сохранены')
    ids=[x.strip() for x in re.split('[,;]',row.get('email_list_ids','')) if x.strip()]
    times=[x.strip() for x in re.split('[,;]',row.get('email_subscribe_times','')) if x.strip()]
    registered=None
    if str(list_id) in ids and len(ids)==len(times):registered=date_utc(times[ids.index(str(list_id))])
    # Contact-wide custom fields can change between events. Only explicit event attribution
    # applied by event_data is accepted as a registration source.
    source=None
    country=clean(row.get('select_047b5cd8') or row.get('country') or row.get('Страна'))
    # Form-specific names take priority over old global contact-card values.
    first=clean(row.get('Name_6da9c889') or row.get('Name') or row.get('name'))
    last=clean(row.get('comment_e68dfc20') or row.get('comment_8de314e3') or row.get('last_name'))
    return dict(phone=clean(row.get('phone') or row.get('mobile_phone') or row.get('Телефон')),email=email,name=' '.join(x for x in [first,last] if x),company=clean(row.get('textLong_6ffdb284') or row.get('company')),country=COUNTRIES.get(country.casefold(),country or 'Не указана'),job_title=clean(row.get('job_title')),registered_at=registered,source=source or 'Не указан',selzy_id=clean(row.get('id')),email_status=clean(row.get('email_status')),first_seen=now)

SCHEMA='''
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS mail_classifications(source_key TEXT PRIMARY KEY,payload TEXT NOT NULL,updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lists(id INTEGER PRIMARY KEY,title TEXT NOT NULL,seen_at TEXT NOT NULL,present INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY,title TEXT NOT NULL,vendor TEXT NOT NULL,dates TEXT NOT NULL DEFAULT '[]',registration_lists TEXT NOT NULL DEFAULT '[]',scenario_ids TEXT NOT NULL DEFAULT '[]',campaign_ids TEXT NOT NULL DEFAULT '[]',landing TEXT,metadata_source TEXT NOT NULL DEFAULT 'list_name',enabled INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS memberships(list_id INTEGER NOT NULL,email TEXT NOT NULL,contact TEXT NOT NULL,active INTEGER NOT NULL DEFAULT 1,first_seen TEXT NOT NULL,last_seen TEXT NOT NULL,PRIMARY KEY(list_id,email));
CREATE TABLE IF NOT EXISTS list_sync(list_id INTEGER PRIMARY KEY,attempted_at TEXT,success_at TEXT,error TEXT,raw_count INTEGER,unique_count INTEGER,duplicates INTEGER);
CREATE TABLE IF NOT EXISTS campaigns(id INTEGER PRIMARY KEY,metadata TEXT NOT NULL,stats TEXT,stats_at TEXT,stats_error TEXT);
CREATE TABLE IF NOT EXISTS scenarios(id TEXT PRIMARY KEY,payload TEXT NOT NULL,source_at TEXT,source_kind TEXT NOT NULL DEFAULT 'xlsx');
CREATE TABLE IF NOT EXISTS observations(event_id TEXT NOT NULL,observed_at TEXT NOT NULL,count INTEGER NOT NULL,PRIMARY KEY(event_id,observed_at));
CREATE TABLE IF NOT EXISTS attendance(event_id TEXT NOT NULL,email TEXT NOT NULL,attended_at TEXT,source TEXT NOT NULL,PRIMARY KEY(event_id,email));
CREATE TABLE IF NOT EXISTS attendance_imports(event_id TEXT PRIMARY KEY,source_at TEXT NOT NULL,count INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY,started_at TEXT NOT NULL,finished_at TEXT,status TEXT NOT NULL,summary TEXT);
CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY,role TEXT NOT NULL,csrf TEXT NOT NULL,expires_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS webhook_events(event_hash TEXT PRIMARY KEY,received_at TEXT NOT NULL,payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS delivery_summaries(campaign_id INTEGER PRIMARY KEY,payload TEXT NOT NULL,source_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS event_audiences(event_id TEXT NOT NULL,list_id INTEGER NOT NULL,source TEXT NOT NULL,PRIMARY KEY(event_id,list_id));
'''

class Store:
    def __init__(self,path):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.db() as db:db.executescript(SCHEMA)
        self.seed()
        self.migrate_landings()
        self.migrate_audiences()
        self.ops=Operations(self)
        self.landings=Landings(self)
        from roadmap import init
        init(self)
        from event_schedule import init as init_schedule
        init_schedule(self)

    def migrate_audiences(self):
        with self.db() as db:
            if db.execute("SELECT 1 FROM meta WHERE key='audience_mapping_v1'").fetchone():return
            for event_id,ids in json.loads((ROOT/'audience_mappings.json').read_text(encoding='utf-8')).items():
                for lid in ids:db.execute('INSERT OR IGNORE INTO event_audiences VALUES(?,?,?)',(event_id,lid,'verified_general_list'))
            db.execute('INSERT INTO meta VALUES(?,?)',('audience_mapping_v1',utcnow()))

    def migrate_landings(self):
        # Versioned correction of verified public landing URLs, preserving subsequent owner edits.
        with self.db() as db:
            if db.execute("SELECT 1 FROM meta WHERE key='landing_catalog_v1'").fetchone():return
            for entry in json.loads((ROOT/'landing_catalog.json').read_text(encoding='utf-8')):
                old=db.execute('SELECT * FROM events WHERE id=?',(entry['id'],)).fetchone()
                event=dict(old) if old else dict(dates=[],campaign_ids=[],scenario_ids=[])
                for key in ('dates','campaign_ids','scenario_ids','registration_lists'):
                    if isinstance(event.get(key),str):event[key]=json.loads(event[key])
                event.update({k:v for k,v in entry.items() if k!='page_id'})
                event['metadata_source']='verified_landing_catalog_2026_10_21'
                self.upsert_event(db,event)
            db.execute('INSERT INTO meta VALUES(?,?)',('landing_catalog_v1',utcnow()))

    @contextmanager
    def db(self):
        db=sqlite3.connect(self.path,timeout=30);db.row_factory=sqlite3.Row
        db.execute('PRAGMA journal_mode=WAL');db.execute('PRAGMA foreign_keys=ON');db.execute('PRAGMA busy_timeout=30000')
        try:
            yield db;db.commit()
        except Exception:db.rollback();raise
        finally:db.close()

    def seed(self):
        path=ROOT/'seed.json'
        with self.db() as db:
            if db.execute("SELECT 1 FROM meta WHERE key='seeded'").fetchone():return
            data=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
            for c in data.get('campaigns',[]):
                s=data.get('stats',{}).get(str(c['id']))
                db.execute('INSERT OR IGNORE INTO campaigns VALUES(?,?,?,?,NULL)',(c['id'],json.dumps(c,ensure_ascii=False),json.dumps(s) if s else None,s.get('retrieved_at') if s else None))
            for s in data.get('scenarios',[]):
                stamp=s.get('exported_at','20261020T114717');dt=datetime.strptime(stamp,'%Y%m%dT%H%M%S').replace(tzinfo=timezone.utc).isoformat()
                db.execute('INSERT OR IGNORE INTO scenarios VALUES(?,?,?,?)',(s['id'],json.dumps(s,ensure_ascii=False),dt,'xlsx'))
            for event in json.loads((ROOT/'event_mappings.json').read_text(encoding='utf-8')):
                self.upsert_event(db,event)
            db.execute('INSERT INTO meta VALUES(?,?)',('seeded',utcnow()))

    def upsert_event(self,db,e):
        fields=('id','title','vendor','dates','registration_lists','scenario_ids','campaign_ids','landing','metadata_source')
        vals=[e.get(k,[] if k in ('dates','registration_lists','scenario_ids','campaign_ids') else None) for k in fields]
        vals=[json.dumps(v,ensure_ascii=False) if isinstance(v,list) else v for v in vals]
        db.execute('INSERT INTO events('+','.join(fields)+') VALUES('+','.join('?' for _ in fields)+') ON CONFLICT(id) DO UPDATE SET '+','.join(k+'=excluded.'+k for k in fields if k!='id'),vals)

    def discover(self,lists):
        if not isinstance(lists,list) or any(not isinstance(row,dict) or not clean(row.get('title')) for row in lists):
            raise IntegrationError('Неверный формат каталога списков Selzy')
        now=utcnow()
        with self.db() as db:
            db.execute('UPDATE lists SET present=0')
            known={int(l) for e in db.execute('SELECT registration_lists FROM events') for l in json.loads(e[0])}
            for l in lists:
                lid=int(l['id']);title=clean(l['title'])
                db.execute('INSERT INTO lists VALUES(?,?,?,1) ON CONFLICT(id) DO UPDATE SET title=excluded.title,seen_at=excluded.seen_at,present=1',(lid,title,now))
                if lid not in known and REGISTRATION_MARKER.search(title):
                    key=name_key(title)
                    pending=[r for r in db.execute("SELECT * FROM events WHERE metadata_source IN ('landing_catalog','owner_schedule') AND registration_lists='[]'") if name_key(r['title']) in registration_keys(title)]
                    same_name=[entry for entry in lists if REGISTRATION_MARKER.search(entry['title']) and name_key(pending[0]['title']) in registration_keys(entry['title'])] if len(pending)==1 else []
                    if len(pending)==1 and len(same_name)==1:
                        db.execute('UPDATE events SET registration_lists=? WHERE id=?',(json.dumps([lid]),pending[0]['id']));known.add(lid);continue
                    self.upsert_event(db,dict(id='selzy-list-'+str(lid),title=registration_title(title) or f'Регистрация #{lid}',vendor=vendor_of(title),registration_lists=[lid],dates=[],scenario_ids=[],campaign_ids=[],metadata_source='registration_list_suffix'))
                    known.add(lid)
            # Auto-pair only exact normalized names; ambiguous bases need an owner mapping.
            def base_name(title):return name_key(re.sub(r'\bобщий\b','',clean(title),flags=re.I))
            general=[l for l in lists if re.search(r'\bобщий\b',l['title'],re.I) and not REGISTRATION_MARKER.search(l['title'])]
            titles={int(l['id']):l['title'] for l in lists}
            for event in db.execute('SELECT id,registration_lists FROM events').fetchall():
                if db.execute('SELECT 1 FROM event_audiences WHERE event_id=?',(event['id'],)).fetchone() or db.execute('SELECT 1 FROM meta WHERE key=?',('audience_override:'+event['id'],)).fetchone():continue
                names={base_name(titles.get(int(lid),'')) for lid in json.loads(event['registration_lists'])}-{''}
                matches=[l for l in general if base_name(l['title']) in names]
                if len(matches)==1:db.execute('INSERT INTO event_audiences VALUES(?,?,?)',(event['id'],int(matches[0]['id']),'exact_general_list_name'))
            audience_ids={r[0] for r in db.execute('SELECT list_id FROM event_audiences')}
            # Absence from a successful getLists is authoritative for list existence.
            present={int(l['id']) for l in lists}
            for lid in known | audience_ids:
                if lid not in present:
                    if lid in known:
                        # Earlier versions deactivated even the most recent successful snapshot.
                        db.execute('UPDATE memberships SET active=1 WHERE list_id=? AND last_seen=(SELECT success_at FROM list_sync WHERE list_id=? AND error=?)',(lid,lid,MISSING_LIST))
                    db.execute('INSERT INTO list_sync(list_id,attempted_at,error) VALUES(?,?,?) ON CONFLICT(list_id) DO UPDATE SET attempted_at=excluded.attempted_at,error=excluded.error',(lid,now,MISSING_LIST))
        return sorted(present & (known | audience_ids),key=lambda lid:(lid not in known,lid))

    def replace_contacts(self,list_id,rows):
        now=utcnow();unique={}
        for row in rows:
            c=normalize_contact(row,list_id,now);key=c['email']
            if key in unique:
                existing=unique[key]
                for k,v in c.items():
                    if v and (not existing.get(k) or existing[k] in ('Не указан','Не указана')):existing[k]=v
                if c['registered_at'] and (not existing['registered_at'] or c['registered_at']<existing['registered_at']):existing['registered_at']=c['registered_at']
            else:unique[key]=c
        with self.db() as db:
            db.execute('UPDATE memberships SET active=0 WHERE list_id=?',(list_id,))
            for email,c in unique.items():
                db.execute('INSERT INTO memberships VALUES(?,?,?,1,?,?) ON CONFLICT(list_id,email) DO UPDATE SET contact=excluded.contact,active=1,last_seen=excluded.last_seen',(list_id,email,json.dumps(c,ensure_ascii=False),now,now))
            db.execute('INSERT INTO list_sync VALUES(?,?,?,NULL,?,?,?) ON CONFLICT(list_id) DO UPDATE SET attempted_at=excluded.attempted_at,success_at=excluded.success_at,error=NULL,raw_count=excluded.raw_count,unique_count=excluded.unique_count,duplicates=excluded.duplicates',(list_id,now,now,len(rows),len(unique),len(rows)-len(unique)))
        return len(unique)

    def fail_list(self,lid,error):
        with self.db() as db:db.execute('INSERT INTO list_sync(list_id,attempted_at,error) VALUES(?,?,?) ON CONFLICT(list_id) DO UPDATE SET attempted_at=excluded.attempted_at,error=excluded.error',(lid,utcnow(),error[:240]))

    def save_campaigns(self,rows):
        with self.db() as db:
            for c in rows:db.execute('INSERT INTO campaigns(id,metadata) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET metadata=excluded.metadata',(int(c['id']),json.dumps(c,ensure_ascii=False)))

    def save_stats(self,cid,stats):
        if not isinstance(stats,dict) or any(type(stats.get(k)) is not int or stats[k]<0 for k in ('sent','delivered','read_unique','clicked_unique')) or any(k in stats and (type(stats[k]) is not int or stats[k]<0) for k in ('unsubscribed','spam')):raise IntegrationError('Неверные счетчики кампании')
        with self.db() as db:db.execute('UPDATE campaigns SET stats=?,stats_at=?,stats_error=NULL WHERE id=?',(json.dumps(stats),utcnow(),cid))

    def save_delivery(self,cid,summary):
        with self.db() as db:db.execute('INSERT OR REPLACE INTO delivery_summaries VALUES(?,?,?)',(cid,json.dumps(summary),utcnow()))

    def delivery_fields(self,db,cid,sent):
        row=db.execute('SELECT * FROM delivery_summaries WHERE campaign_id=?',(cid,)).fetchone()
        if not row:return dict(errors=None,bounce=None)
        d=json.loads(row['payload']);counts=d['status_counts'];errors=sum(n for k,n in counts.items() if k.startswith('err_'))
        hard={'err_user_unknown','err_user_inactive','err_mailbox_discarded','err_domain_inactive'}
        bounce_statuses=hard|{'err_mailbox_full','err_destination_misconfigured','err_spam_rejected','err_too_large','err_giveup','err_spam_may_retry','err_delivery_failed'}
        known_non_bounce={'ok_sent','ok_delivered','ok_read','ok_link_visited','ok_unsubscribed','ok_spam_folder','ok_fbl','ok_spam','not_sent','err_will_retry','err_resend','err_internal','err_unsubscribed','err_skip_letter','err_not_available','err_unreachable','skip_dup_unreachable','skip_dup_temp_unreachable','skip_dup_mailbox_full'}
        complete=d['recipients']==sent and set(counts).issubset(bounce_statuses|known_non_bounce) and not set(counts).intersection({'ok_sent','not_sent','err_will_retry','err_resend'})
        bounced=sum(counts.get(k,0) for k in bounce_statuses)
        return dict(errors=errors,bounced=bounced if complete else None,bounce=bounced/sent*100 if complete and sent else None,delivery_status_counts=counts,delivery_source_at=row['source_at'],confirmed_hard_bounces=sum(counts.get(k,0) for k in hard),delivery_classification_complete=complete)

    def event_data(self,db,e,test_ctx=None,include_tests=False):
        test_ctx=test_ctx or test_context(db)
        e=dict(e)
        e['show_in_landings']=bool(db.execute('SELECT 1 FROM meta WHERE key=?',('show_in_landings:'+e['id'],)).fetchone())
        regions=db.execute('SELECT value FROM meta WHERE key=?',('event_regions:'+e['id'],)).fetchone()
        e['regions']=json.loads(regions[0]) if regions else []
        for k in ('dates','registration_lists','scenario_ids','campaign_ids'):e[k]=list(dict.fromkeys(json.loads(e[k])))
        contacts={};sync=[]
        for lid in e['registration_lists']:
            state=db.execute('SELECT * FROM list_sync WHERE list_id=?',(lid,)).fetchone();sync.append(dict(state) if state else {'list_id':lid,'success_at':None,'error':'Еще не загружено'})
            for row in db.execute('SELECT * FROM memberships WHERE list_id=? AND active=1',(lid,)):
                c=json.loads(row['contact']);c['first_seen']=row['first_seen'];c['registration_day']=date_local(c['registered_at']);c['list_ids']=[lid]
                if row['email'] not in contacts:contacts[row['email']]=c
                else:
                    old=contacts[row['email']];old['list_ids'].append(lid)
                    if c['registered_at'] and (not old['registered_at'] or c['registered_at']<old['registered_at']):old['registered_at']=c['registered_at'];old['registration_day']=c['registration_day']
        for email,c in contacts.items():c['registration_id']=hashlib.sha256((e['id']+'|'+email).encode()).hexdigest()
        for r in db.execute('SELECT * FROM registration_attribution WHERE event_id=?',(e['id'],)):
            if r['email'] in contacts:contacts[r['email']].update(source=r['source'],utm_medium=r['medium'],utm_campaign=r['campaign'],utm_content=r['content'],source_evidence=r['evidence'])
        e['contacts']=list(contacts.values());e['sync']=sync;e['attendance']=[dict(r) for r in db.execute('SELECT email,attended_at,source FROM attendance WHERE event_id=?',(e['id'],))]
        e['registration_sources']=[dict(id=lid,title=(db.execute('SELECT title FROM lists WHERE id=?',(lid,)).fetchone() or [str(lid)])[0]) for lid in e['registration_lists']]
        e['scenarios']=[]
        invited=set();e['invitation_lists']=[r[0] for r in db.execute('SELECT list_id FROM event_audiences WHERE event_id=? ORDER BY list_id',(e['id'],))];e['invitation_sync']=[];e['invitation_sources']=[]
        for lid in e['invitation_lists']:
            stamp=db.execute('SELECT * FROM list_sync WHERE list_id=?',(lid,)).fetchone()
            e['invitation_sync'].append(dict(stamp) if stamp else dict(list_id=lid,success_at=None,error='Еще не загружено'))
            title=db.execute('SELECT title FROM lists WHERE id=?',(lid,)).fetchone()
            e['invitation_sources'].append(dict(id=lid,title=title[0] if title else str(lid)))
            invited.update(r[0] for r in db.execute('SELECT email FROM memberships WHERE list_id=? AND active=1',(lid,)))
        e['_invited_emails']=invited
        attendance_import=db.execute('SELECT * FROM attendance_imports WHERE event_id=?',(e['id'],)).fetchone();e['attendance_import']=dict(attendance_import) if attendance_import else None
        messages=[]
        for sid in e['scenario_ids']:
            row=db.execute('SELECT * FROM scenarios WHERE id=?',(sid,)).fetchone()
            if not row:continue
            payload=json.loads(row['payload'])
            e['scenarios'].append(dict(id=sid,name=payload.get('name',sid),source_at=row['source_at'],period=payload.get('_period','20.09–20.10.2026'),email_blocks=sum(b.get('type')=='email.message' and (include_tests or not excluded_test_campaign({},test_ctx,'scenario:'+sid+':'+b['id'],title=b.get('details') or b.get('name',''),scenario=payload.get('name',''))) for b in payload['blocks'])))
            for b in payload['blocks']:
                if b.get('type')!='email.message':continue
                if not include_tests and excluded_test_campaign({},test_ctx,'scenario:'+sid+':'+b['id'],title=b.get('details') or b.get('name',''),scenario=payload.get('name','')):continue
                if any(m['id']==b['id'] and m.get('scenario_id')==sid for m in messages):continue
                label=(b.get('details') or '')+' '+b['name'];role='invitation' if re.search('приглаш|регистрация открыта|успейте зарегистрироваться',label,re.I) else 'confirmation' if re.search('подтвержден|подтверждение|вы зарегистрированы',label,re.I) else 'support' if re.search('персональное|через .*нач|начало через',label,re.I) else 'unclassified'
                s=b['statuses'];messages.append(dict(id=b['id'],title=b.get('details') or b['name'],role=role,source='scenario_xlsx',source_at=row['source_at'],period=payload.get('_period','20.09–20.10.2026'),sent=s.get('ok_sent'),delivered=s.get('ok_delivered'),opened=s.get('ok_read'),clicked=s.get('ok_link_visited'),errors=s.get('error'),unsubscribed=None,spam=None,bounce=None,raw_statuses=s,scenario_id=sid,scenario_name=payload.get('name',sid)))
        for cid in e['campaign_ids']:
            row=db.execute('SELECT * FROM campaigns WHERE id=?',(cid,)).fetchone()
            if row and not include_tests and excluded_test_campaign(json.loads(row['metadata']),test_ctx,'api:'+str(cid)):continue
            if row:
                c=json.loads(row['metadata']);s=json.loads(row['stats']) if row['stats'] else {};messages.append(dict(id=str(cid),title=c['subject'],role='unclassified',source='campaign_api',source_at=row['stats_at'],period='Накопительно с '+(date_local(c['start_time']) or '—'),sent=s.get('sent'),delivered=s.get('delivered'),opened=s.get('read_unique'),clicked=s.get('clicked_unique'),errors=None,unsubscribed=s.get('unsubscribed'),spam=s.get('spam'),bounce=None))
                messages[-1].update(self.delivery_fields(db,cid,s.get('sent')))
            else:messages.append(dict(id=str(cid),title='Кампания #'+str(cid),role='unclassified',source='campaign_api',source_at=None,period='',sent=None,delivered=None,opened=None,clicked=None,errors=None,unsubscribed=None,spam=None,bounce=None))
        e['landing_page']=self.landings.event_status(db,e['id'])
        from event_schedule import read as read_schedule
        e['schedule']=read_schedule(db,e['id'])
        if e['schedule'] and 'dates' in e['schedule'].get('manual_fields',[]):e['dates']=e['schedule'].get('dates',[])
        from roadmap import in_scope
        e['roadmap']=[json.loads(r[0]) for r in db.execute('SELECT r.payload FROM roadmap_rows r JOIN roadmap_links l ON r.id=l.row_id WHERE l.event_id=? AND r.present=1',(e['id'],)) if in_scope(json.loads(r[0]))]
        e['roadmap_codes']=list(dict.fromkeys(r['code'] for r in e['roadmap'] if r.get('code')))
        review=db.execute('SELECT value FROM meta WHERE key=?',('roadmap_review:'+e['id'],)).fetchone()
        e['roadmap_review']=review[0] if review else ''
        name=db.execute('SELECT value FROM meta WHERE key=?',('roadmap_name:'+e['id'],)).fetchone()
        e['roadmap_name']=name[0] if name else ''
        e['source_title']=e['title']
        e['messages']=messages;return e

    def report(self,filters=None,with_contacts=False,include_tests=False):
        f=filters or {};now=datetime.now(timezone.utc);results=[];unique_people=set()
        with self.db() as db:setting=db.execute("SELECT value FROM meta WHERE key='sync_interval'").fetchone()
        stale_after=max(1800,2*int(setting[0] if setting else os.getenv('SYNC_INTERVAL_SECONDS','900')))
        with self.db() as db:
            test_ctx=test_context(db)
            for row in db.execute('SELECT * FROM events WHERE enabled=1 ORDER BY title'):
                e=self.event_data(db,row,test_ctx,include_tests)
                e['event_phase']=event_phase(e['dates'])
                e['reporting_eligible']=bool(e['landing_page'] and e['dates'] and max(e['dates'])>=REPORTING_START)
                e['reporting_undated']=bool(e['landing_page'] and not e['dates'])
                if f.get('scope')=='reporting' and not e['reporting_eligible']:continue
                if f.get('scope')=='reporting_undated' and not e['reporting_undated']:continue
                if f.get('scope') in ('reporting','reporting_undated') and f.get('phase') in ('upcoming','past') and e['event_phase']!=f['phase']:continue
                if f.get('scope') in ('upcoming','past','undated') and e['event_phase']!=f['scope']:continue
                if f.get('scope')=='landings' and not (e['landing'] or e['landing_page'] or e['show_in_landings']):continue
                if f.get('scope')=='archive' and (e['landing'] or e['landing_page'] or e['show_in_landings']):continue
                if f.get('vendor') and e['vendor']!=f['vendor']:continue
                if f.get('event') and e['id'] not in f['event'].split(','):continue
                if f.get('event_from') or f.get('event_to'):
                    if not any((not f.get('event_from') or d>=f['event_from']) and (not f.get('event_to') or d<=f['event_to']) for d in e['dates']):continue
                contacts=e['contacts'];selected=[]
                for c in contacts:
                    if f.get('country') and c['country']!=f['country']:continue
                    if f.get('source') and c['source']!=f['source']:continue
                    day=c['registration_day']
                    if f.get('scope') in ('reporting','reporting_undated') and (not day or day<REPORTING_START):continue
                    if f.get('from') or f.get('to'):
                        if not day:continue
                        if f.get('from') and day<f['from']:continue
                        if f.get('to') and day>f['to']:continue
                    if f.get('q') and f['q'].casefold() not in ' '.join(str(c.get(k,'')) for k in ('email','name','phone','company','country')).casefold():continue
                    selected.append(c)
                valid=bool(e['registration_lists']) and all(s.get('success_at') for s in e['sync'])
                e['registration_archive']=any(s.get('success_at') and s.get('error')==MISSING_LIST for s in e['sync'])
                e['registrations']=len(selected) if valid else None;e['current_total']=len(contacts) if valid else None
                invited=e.pop('_invited_emails')
                audience_valid=bool(e['invitation_lists']) and all(s.get('success_at') and s.get('error')!=MISSING_LIST for s in e['invitation_sync'])
                matched=len({c['email'] for c in selected}&invited) if valid and audience_valid else None
                denominator=len(invited) if audience_valid else None
                for c in selected:c['in_invitation_base']=c['email'] in invited if audience_valid else None
                e['conversion']=dict(rate=matched/denominator*100 if matched is not None and denominator else None,invited=denominator,registered_from_invited=matched,registered_outside_invited=len(selected)-matched if matched is not None else None,method='Пересечение уникальных email: общий → регистрация; не атрибуция перехода из письма',denominator_scope='Весь текущий общий список; фильтры регистрации применяются к числителю',stale=any(s.get('error') or not s.get('success_at') or (now-datetime.fromisoformat(s['success_at'])).total_seconds()>stale_after for s in e['invitation_sync']))
                e['duplicates_removed']=sum(s.get('duplicates') or 0 for s in e['sync']);e['unknown_registration_dates']=sum(not c['registration_day'] for c in selected)
                e['stale']=any(s.get('error') or not s.get('success_at') or (now-datetime.fromisoformat(s['success_at'])).total_seconds()>stale_after for s in e['sync']) if e['registration_lists'] else False
                e['countries']=self.group(selected,'country');e['sources']=self.group(selected,'source');e['timeline']=self.group([c for c in selected if c['registration_day']],'registration_day')
                registered={c['email'] for c in selected};e['attended']=len({a['email'] for a in e['attendance']} & registered) if e['attendance_import'] else None
                if valid:unique_people.update(registered)
                e['attended_total']=len(e['attendance']) if e['attendance_import'] else None
                if not valid:e['attended']=None
                self.ops.enrich_event(db,e,selected)
                if not with_contacts:e.pop('contacts');e.pop('attendance')
                else:e['contacts']=selected
                results.append(e)
            run=db.execute('SELECT * FROM runs ORDER BY id DESC LIMIT 1').fetchone()
            last_success=db.execute("SELECT finished_at FROM runs WHERE status='completed' ORDER BY id DESC LIMIT 1").fetchone()
            included=[r for r in db.execute('SELECT id,metadata,stats FROM campaigns') if include_tests or not excluded_test_campaign(json.loads(r['metadata']),test_ctx,'api:'+str(r['id']))]
            campaign_counts=(len(included),sum(r['stats'] is not None for r in included))
        return dict(generated_at=utcnow(),events=results,summary={'registrations':sum(e['registrations'] or 0 for e in results),'unique_people':len(unique_people),'events_with_counts':sum(e['registrations'] is not None for e in results),'events_without_counts':sum(e['registrations'] is None for e in results)},filters=f,sync=dict(run) if run else None,last_complete_sync=last_success[0] if last_success else None,interval_seconds=int(os.getenv('SYNC_INTERVAL_SECONDS','900')),coverage={'campaigns':campaign_counts[0],'campaigns_with_stats':campaign_counts[1]},definitions={'registration_identity':'email.strip().casefold() внутри мероприятия; +алиасы не объединяются','tests':'TEST исключены: подтверждённые тестовые аудитории, явные названия и ручные отметки; размер аудитории не используется','sources':'Только фактические поля источника; название списка не выдается за источник перехода','scenario_metrics':'Снимок XLSX; не обновляется API-сборщиком автоматически','date_filter':'Даты регистрации в UTC+5; записи без фактической даты не входят в ограниченный по датам срез'})

    def commercial(self,event_id):
        events=[]
        now=datetime.now(timezone.utc)
        with self.db() as db:
            db.execute('BEGIN')
            setting=db.execute("SELECT value FROM meta WHERE key='sync_interval'").fetchone()
            freshness=max(1800,2*int(setting[0] if setting else os.getenv('SYNC_INTERVAL_SECONDS','900')))

            def list_state(ids):
                states=[db.execute('SELECT success_at,error FROM list_sync WHERE list_id=?',(lid,)).fetchone() for lid in ids]
                stamps=[row['success_at'] for row in states if row and row['success_at']]
                complete=bool(ids) and len(stamps)==len(ids)
                current=complete and all(not row['error'] for row in states) and (now-datetime.fromisoformat(min(stamps))).total_seconds()<=freshness
                return complete,current,min(stamps,default=None),any(row and row['error']==MISSING_LIST for row in states)

            for event in db.execute("SELECT id,title,vendor,landing,dates,registration_lists FROM events WHERE enabled=1 ORDER BY title"):
                ids=json.loads(event['registration_lists'])
                page=self.landings.event_status(db,event['id'])
                complete,current,updated_at,archived=list_state(ids)
                emails=set()
                contacts={}
                for lid in ids:
                    for row in db.execute('SELECT email,contact FROM memberships WHERE list_id=? AND active=1',(lid,)):
                        emails.add(row['email'])
                        if event_id!=event['id']:continue
                        contact=json.loads(row['contact'])
                        existing=contacts.setdefault(row['email'],{'email':row['email']})
                        for key in ('name','phone','company','job_title'):
                            existing[key]=existing.get(key) or contact.get(key,'')
                        stamp=contact.get('registered_at')
                        if stamp and (not existing.get('registered_at') or stamp<existing['registered_at']):
                            existing['registered_at']=stamp
                audiences=[row[0] for row in db.execute('SELECT list_id FROM event_audiences WHERE event_id=?',(event['id'],))]
                _,audience_current,_,_=list_state(audiences)
                unregistered=None
                if current and audience_current:
                    invited={row[0] for lid in audiences for row in db.execute('SELECT email FROM memberships WHERE list_id=? AND active=1',(lid,))}
                    unregistered=sorted(invited-emails)
                item=dict(id=event['id'],title=event['title'],dates=json.loads(event['dates']),registrations=len(emails) if complete else None,
                          unregistered=len(unregistered) if unregistered is not None else None,updated_at=updated_at,stale=not current,archived=archived)
                item.update(vendor=event['vendor'],landing=event['landing'],landing_page=page)
                from event_schedule import read as read_schedule
                item['schedule']=read_schedule(db,event['id'])
                if item['schedule'] and 'dates' in item['schedule'].get('manual_fields',[]):
                    item['dates']=item['schedule'].get('dates',[])
                item['event_phase']=event_phase(item['dates'])
                item['reporting_eligible']=bool(page and item['dates'] and max(item['dates'])>=REPORTING_START)
                item['reporting_undated']=bool(page and not item['dates'])
                if event_id==event['id']:
                    item.update(contacts=sorted(contacts.values(),key=lambda row:(row['name'].casefold(),row['email'])),
                                unregistered_emails=unregistered)
                events.append(item)
        return {'events':sorted(events, key=landing_order)}

    def import_scenario(self,sid,content,period,name=None):
        import zipfile
        from openpyxl import load_workbook
        if not re.fullmatch(r'[0-9a-f-]{36}',sid):raise ValueError('Неверный ID сценария')
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            if sum(i.file_size for i in z.infolist())>20_000_000 or len(z.infolist())>100:raise ValueError('Слишком большой распакованный XLSX')
        ws=load_workbook(io.BytesIO(content),read_only=True,data_only=True,keep_links=False).active
        rows=ws.iter_rows(values_only=True);header=next(rows,None)
        if not header or tuple(header[:6])!=('Block ID','Block Name','Channel / Block Type','Status','Details','Contacts'):raise ValueError('Неизвестный формат отчета сценария Selzy')
        blocks={}
        for index,row in enumerate(rows):
            if index>10000:raise ValueError('Слишком много строк')
            bid,block_name,kind,status,details,n=row[:6]
            if not bid:continue
            if isinstance(n,str) and re.fullmatch(r'[0-9]+',n.strip()):n=int(n.strip())
            if type(n) is not int or n<0:raise ValueError('Число событий должно быть неотрицательным целым')
            count=n
            b=blocks.setdefault(str(bid),dict(id=str(bid),name=str(block_name or ''),type=str(kind),details=details,statuses={},reported={}))
            if status in b['statuses']:raise ValueError('Повторный статус блока в XLSX')
            b['statuses'][str(status)]=count
        with self.db() as db:
            old=db.execute('SELECT payload FROM scenarios WHERE id=?',(sid,)).fetchone()
            if not old and not name:raise ValueError('Укажите название нового сценария')
            payload=json.loads(old[0]) if old else {'name':name}
            if name:payload['name']=name
            payload['blocks']=list(blocks.values());payload['_period']=period
            db.execute('INSERT INTO scenarios(id,payload,source_at,source_kind) VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload,source_at=excluded.source_at,source_kind=excluded.source_kind',(sid,json.dumps(payload,ensure_ascii=False),utcnow(),'owner_xlsx'))
        return len(blocks)

    @staticmethod
    def group(rows,key):
        out={}
        for r in rows:out[r[key]]=out.get(r[key],0)+1
        return [{'name':k,'count':v} for k,v in sorted(out.items())]

    def observe(self):
        data=self.report()
        with self.db() as db:
            for e in data['events']:
                if e['current_total'] is not None:db.execute('INSERT OR REPLACE INTO observations VALUES(?,?,?)',(e['id'],utcnow(),e['current_total']))

    def observations(self,event_id):
        with self.db() as db:return [dict(r) for r in db.execute('SELECT observed_at,count FROM observations WHERE event_id=? ORDER BY observed_at',(event_id,))]

    def update_event(self,event_id,changes):
        allowed={'title','vendor','dates','registration_lists','invitation_lists','scenario_ids','campaign_ids','landing','show_in_landings','regions','roadmap_name','enabled'}
        if any(k not in allowed for k in changes):raise ValueError('Недопустимое поле мероприятия')
        if 'dates' in changes:
            from event_schedule import validate
            validate({'dates':changes['dates']})
        with self.db() as db:
            row=db.execute('SELECT * FROM events WHERE id=?',(event_id,)).fetchone()
            if not row:
                if not isinstance(event_id,str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,99}',event_id) or not clean(changes.get('title')) or not clean(changes.get('vendor')) or not clean(changes.get('landing')):
                    raise ValueError('Для нового мероприятия нужны ID, название, вендор и ссылка лендинга')
                event=dict(id=event_id,dates='[]',registration_lists='[]',scenario_ids='[]',campaign_ids='[]')
            else:event=dict(row)
            for k in ('dates','registration_lists','scenario_ids','campaign_ids'):event[k]=json.loads(event[k])
            changes=dict(changes)
            if 'enabled' in changes:
                enabled=changes.pop('enabled')
                if type(enabled) is not bool:raise ValueError('Неверный признак видимости мероприятия')
                db.execute('UPDATE events SET enabled=? WHERE id=?',(enabled,event_id))
            if 'roadmap_name' in changes:
                name=changes.pop('roadmap_name')
                if not isinstance(name,str) or len(name)>500:raise ValueError('Неверное название roadmap')
                db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',('roadmap_name:'+event_id,name.strip()))
            if 'regions' in changes:
                regions=changes.pop('regions')
                if not isinstance(regions,list) or len(regions)>20 or any(not isinstance(v,str) or not v.strip() or len(v)>80 for v in regions):raise ValueError('Неверные регионы мероприятия')
                db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',('event_regions:'+event_id,json.dumps(list(dict.fromkeys(regions)),ensure_ascii=False)))
            if 'show_in_landings' in changes:
                show=changes.pop('show_in_landings')
                if type(show) is not bool:raise ValueError('Неверный признак показа лендинга')
                if show:db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',('show_in_landings:'+event_id,utcnow()))
                else:db.execute('DELETE FROM meta WHERE key=?',('show_in_landings:'+event_id,))
            if 'invitation_lists' in changes:
                ids=changes.pop('invitation_lists')
                db.execute('DELETE FROM event_audiences WHERE event_id=?',(event_id,))
                for lid in set(ids):db.execute('INSERT INTO event_audiences VALUES(?,?,?)',(event_id,lid,'owner_mapping'))
                db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',('audience_override:'+event_id,utcnow()))
            event.update(changes);event['metadata_source']='owner_mapping';self.upsert_event(db,event)
        if 'dates' in changes:
            from event_schedule import save_manual
            save_manual(self,event_id,{'dates':changes['dates']})

    def save_attendance(self,event_id,rows):
        normalized={}
        for row in rows:
            e=email_key(row.get('email'))
            if not e or '@' not in e:raise ValueError('У каждой строки посещения нужен email')
            normalized[e]=date_utc(row.get('attended_at'))
        with self.db() as db:
            if not db.execute('SELECT 1 FROM events WHERE id=?',(event_id,)).fetchone():raise ValueError('Мероприятие не найдено')
            db.execute('DELETE FROM attendance WHERE event_id=?',(event_id,))
            for email,at in normalized.items():db.execute('INSERT INTO attendance VALUES(?,?,?,?)',(event_id,email,at,'owner_csv'))
            db.execute('INSERT OR REPLACE INTO attendance_imports VALUES(?,?,?)',(event_id,utcnow(),len(normalized)))
            # This explicit later attendance upload supersedes an older outcomes upload.
            db.execute("DELETE FROM outcome_stage_imports WHERE event_id=? AND stage='attended'",(event_id,))
        return len(normalized)

class Collector:
    def __init__(self,store,client):self.store=store;self.client=client;self.lock=threading.Lock()
    def run(self):
        if not self.lock.acquire(blocking=False):return False
        summary={'registration_lists':0,'invitation_lists':0,'contacts':0,'errors':[],'campaigns_updated':0}
        with self.store.db() as db:run_id=db.execute("INSERT INTO runs(started_at,status) VALUES(?,'running')",(utcnow(),)).lastrowid
        try:
            self.store.ops.progress(run_id,'lists',detail='Получение каталога списков')
            lists=self.client.call('getLists');ids=self.store.discover(lists)
            with self.store.db() as db:audience_ids={r[0] for r in db.execute('SELECT list_id FROM event_audiences')}
            with self.store.db() as db:registration_ids={lid for row in db.execute('SELECT registration_lists FROM events') for lid in json.loads(row[0])}
            # Registrations are synchronized first, independently and atomically per list.
            for index,lid in enumerate(ids):
                audience_only=lid in audience_ids and lid not in registration_ids
                self.store.ops.progress(run_id,'registrations',index,len(ids),'Общий список #'+str(lid) if audience_only else 'Регистрации #'+str(lid))
                try:
                    summary['contacts']+=self.store.replace_contacts(lid,self.client.contacts(lid,identity_only=audience_only))
                    summary['invitation_lists' if audience_only else 'registration_lists']+=1
                except IntegrationError as e:self.store.fail_list(lid,str(e));summary['errors'].append({'list':lid,'error':str(e)})
            self.store.observe()
            if self.store.ops.snapshot_due():
                self.store.ops.progress(run_id,'database',detail='Снимок размера и активности базы')
                try:self.store.ops.snapshot(self.client.database_snapshot())
                except IntegrationError as e:
                    with self.store.db() as db:db.execute("INSERT OR REPLACE INTO meta VALUES('base_snapshot_attempt',?)",(json.dumps(dict(at=utcnow(),error=str(e))),))
                    summary['errors'].append({'database':str(e)})
            self.store.ops.progress(run_id,'campaigns',detail='Каталог обычных рассылок')
            campaigns=self.client.campaigns();self.store.save_campaigns(campaigns)
            # Keep test statistics in history. Reporting filters exclude tests from work KPIs.
            now=datetime.now(timezone.utc)
            with self.store.db() as db:cache={r['id']:dict(r) for r in db.execute('SELECT id,stats_at,stats FROM campaigns')}
            refresh=[]
            for c in campaigns:
                at=date_utc(c.get('start_time'));old=cache.get(int(c['id']),{});stamp=date_utc(old.get('stats_at'))
                recent=bool(at and (now-datetime.fromisoformat(at)).days<30)
                expired=not stamp or (now-datetime.fromisoformat(stamp)).total_seconds()>(900 if recent else 86400)
                if expired or not old.get('stats'):refresh.append(c)
            # Bound old backfill; new/recent campaigns always have priority.
            refresh.sort(key=lambda c:c.get('start_time',''),reverse=True)
            for index,c in enumerate(refresh[:200]):
                self.store.ops.progress(run_id,'campaign_stats',index,min(200,len(refresh)),'Кампания #'+str(c['id']))
                try:self.store.save_stats(int(c['id']),self.client.call('getCampaignCommonStats',campaign_id=c['id']));summary['campaigns_updated']+=1
                except IntegrationError as e:summary['errors'].append({'campaign':c['id'],'error':str(e)})
            with self.store.db() as db:
                linked={int(cid) for row in db.execute('SELECT campaign_ids FROM events') for cid in json.loads(row[0])}
                detail_cache={r['campaign_id']:r['source_at'] for r in db.execute('SELECT * FROM delivery_summaries')}
            detail_candidates=sorted(campaigns,key=lambda c:(int(c['id']) in linked,c.get('start_time','')),reverse=True)
            done=0
            for c in detail_candidates:
                cid=int(c['id']);stamp=date_utc(detail_cache.get(cid))
                campaign_at=date_utc(c.get('start_time'));recent=bool(campaign_at and (now-datetime.fromisoformat(campaign_at)).days<30)
                if stamp and (now-datetime.fromisoformat(stamp)).total_seconds()<(900 if recent else 86400):continue
                if done>=12:break
                self.store.ops.progress(run_id,'delivery_details',done,12,'Статусы доставки #'+str(cid))
                try:self.store.save_delivery(cid,self.client.delivery(cid));done+=1
                except IntegrationError as e:summary['errors'].append({'delivery_campaign':cid,'error':str(e)});done+=1
            summary['delivery_reports_updated']=done
            from event_schedule import refresh as refresh_schedule
            summary['event_schedules']=refresh_schedule(self.store)
            status='partial' if summary['errors'] else 'completed'
        except Exception as e:
            status='failed';summary['errors'].append({'error':str(e) if isinstance(e,IntegrationError) else 'Внутренняя ошибка синхронизации'})
        finally:
            with self.store.db() as db:db.execute('UPDATE runs SET finished_at=?,status=?,summary=? WHERE id=?',(utcnow(),status,json.dumps(summary,ensure_ascii=False),run_id))
            self.store.ops.progress(run_id,status,detail='Цикл завершен')
            try:self.store.ops.backup()
            except Exception:pass
            self.lock.release()
        return summary
