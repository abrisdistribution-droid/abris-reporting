"""Event logistics: protected owner values and conservative public-page extraction."""
import json,re,hashlib,urllib.request,urllib.error
from datetime import date,datetime,timezone,timedelta
from html.parser import HTMLParser
from urllib.parse import urlsplit
from pathlib import Path
from integration import utcnow

SCHEMA='''CREATE TABLE IF NOT EXISTS event_schedules(event_id TEXT PRIMARY KEY,manual TEXT NOT NULL DEFAULT '{}',extracted TEXT NOT NULL DEFAULT '{}',checked_at TEXT,error TEXT);
CREATE TABLE IF NOT EXISTS event_schedule_history(id INTEGER PRIMARY KEY,event_id TEXT NOT NULL,at TEXT NOT NULL,source TEXT NOT NULL,payload TEXT NOT NULL);'''
FIELDS={'dates','time','timezone','city','venue','format','review','date_candidates'}
MONTHS={'января':1,'февраля':2,'марта':3,'апреля':4,'мая':5,'июня':6,'июля':7,'августа':8,'сентября':9,'октября':10,'ноября':11,'декабря':12,
        'january':1,'february':2,'march':3,'april':4,'may':5,'june':6,'july':7,'august':8,'september':9,'october':10,'november':11,'december':12}

def validate(values):
    if not isinstance(values,dict) or set(values)-FIELDS:raise ValueError('Неверные поля расписания')
    for k,v in values.items():
        if k in ('dates','date_candidates'):
            if not isinstance(v,list) or len(v)>31:raise ValueError('Нужен список дат')
            for day in v:
                if not isinstance(day,str) or date.fromisoformat(day).isoformat()!=day:raise ValueError('Дата должна быть YYYY-MM-DD')
        elif not isinstance(v,str) or len(v)>500:raise ValueError('Слишком длинное или неверное значение расписания')
    if values.get('format') not in (None,'','online','offline','hybrid'):raise ValueError('Неизвестный формат')
    return values

def init(store):
    with store.db() as db:
        db.executescript(SCHEMA)
        if db.execute("SELECT 1 FROM meta WHERE key='owner_schedule_20261124_v1'").fetchone():return
        entries=json.loads((Path(__file__).parent/'event_schedule_owner.json').read_text(encoding='utf8'))
        for entry in entries:
            eid=entry['id'];values=validate(entry['schedule'])
            if not db.execute('SELECT 1 FROM events WHERE id=?',(eid,)).fetchone():
                store.upsert_event(db,dict(id=eid,title=entry['title'],vendor=entry['vendor'],dates=[],registration_lists=[],scenario_ids=[],campaign_ids=[],landing=None,metadata_source='owner_schedule'))
            db.execute('INSERT OR IGNORE INTO event_schedules(event_id,manual) VALUES(?,?)',(eid,json.dumps(values,ensure_ascii=False)))
            if 'dates' in values:db.execute('UPDATE events SET dates=? WHERE id=?',(json.dumps(values['dates']),eid))
            db.execute('INSERT INTO event_schedule_history(event_id,at,source,payload) VALUES(?,?,?,?)',(eid,utcnow(),'owner_table_20261124',json.dumps(values,ensure_ascii=False)))
        db.execute("INSERT INTO meta VALUES('owner_schedule_20261124_v1',?)",(utcnow(),))

def read(db,eid):
    row=db.execute('SELECT * FROM event_schedules WHERE event_id=?',(eid,)).fetchone()
    if not row:return None
    manual=json.loads(row['manual']);extracted=json.loads(row['extracted']);auto=extracted.get('values',{})
    values={**auto,**manual};conflicts=[k for k in auto if k in manual and manual[k] and auto[k]!=manual[k]]
    return dict(**values,manual_fields=list(manual),source_url=extracted.get('url'),checked_at=row['checked_at'],
                source='owner' if manual else 'landing',error=row['error'],conflicts=conflicts,
                candidate=auto if conflicts else None,evidence=extracted.get('evidence',[]))

def save_manual(store,eid,values):
    validate(values)
    with store.db() as db:
        if not db.execute('SELECT 1 FROM events WHERE id=?',(eid,)).fetchone():raise ValueError('Мероприятие не найдено')
        old=db.execute('SELECT manual FROM event_schedules WHERE event_id=?',(eid,)).fetchone();manual=json.loads(old[0]) if old else {};manual.update(values)
        db.execute('INSERT INTO event_schedules(event_id,manual) VALUES(?,?) ON CONFLICT(event_id) DO UPDATE SET manual=excluded.manual',(eid,json.dumps(manual,ensure_ascii=False)))
        if 'dates' in values:db.execute('UPDATE events SET dates=? WHERE id=?',(json.dumps(values['dates']),eid))
        db.execute('INSERT INTO event_schedule_history(event_id,at,source,payload) VALUES(?,?,?,?)',(eid,utcnow(),'owner',json.dumps(manual,ensure_ascii=False)))
    store.ops.audit('event_schedule_changed',eid)

class Page(HTMLParser):
    def __init__(self):super().__init__();self.hidden=0;self.script=False;self.chunks=[];self.jsonld=[];self.buf=[]
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag in ('style','script'):
            self.hidden+=1
            if tag=='script' and a.get('type')=='application/ld+json':self.script=True;self.buf=[]
        if tag in ('p','div','h1','h2','h3','br','li','td','section'):self.chunks.append('\n')
    def handle_endtag(self,tag):
        if tag=='script' and self.script:
            try:self.jsonld.append(json.loads(''.join(self.buf)))
            except ValueError:pass
            self.script=False
        if tag in ('style','script'):self.hidden=max(0,self.hidden-1)
    def handle_data(self,data):
        if self.script:self.buf.append(data)
        elif not self.hidden:self.chunks.append(data)

def extract(html,url):
    page=Page();page.feed(html);text='\n'.join(re.sub(r'\s+',' ',x).strip() for x in ''.join(page.chunks).splitlines() if x.strip())
    values={};evidence=[];events=[]
    def walk(node):
        if isinstance(node,list):
            for item in node:walk(item)
        elif isinstance(node,dict):
            types=node.get('@type',[]);types=[types] if isinstance(types,str) else types
            if any(isinstance(t,str) and t.endswith('Event') for t in types) and node.get('startDate'):events.append(node)
            for key in ('@graph','subEvent'):walk(node.get(key))
    for item in page.jsonld:walk(item)
    structured=[]
    for e in events:
        try:
            raw=e['startDate'];day=date.fromisoformat(raw[:10]).isoformat();item={'dates':[day]}
            end_day=e.get('endDate','')[:10]
            if end_day:
                delta=(date.fromisoformat(end_day)-date.fromisoformat(day)).days
                if 0<delta<31:item['dates']=[(date.fromisoformat(day)+timedelta(days=i)).isoformat() for i in range(delta+1)]
            if 'T' in raw:
                dt=datetime.fromisoformat(raw.replace('Z','+00:00'));end=e.get('endDate','');item['time']=dt.strftime('%H:%M')+(('–'+datetime.fromisoformat(end.replace('Z','+00:00')).strftime('%H:%M')) if 'T' in end else '')
                if dt.utcoffset() is not None:item['timezone']='UTC'+dt.strftime('%z')[:3]+':'+dt.strftime('%z')[3:]
            loc=e.get('location',{})
            attendance=str(e.get('eventAttendanceMode',''))
            if attendance.endswith('OnlineEventAttendanceMode'):item['format']='online'
            elif attendance.endswith('OfflineEventAttendanceMode'):item['format']='offline'
            if isinstance(loc,dict):
                if loc.get('@type')=='VirtualLocation':item['format']='online'
                address=loc.get('address',{})
                if isinstance(address,dict) and address.get('addressLocality'):item['city']=str(address['addressLocality'])[:200]
                if loc.get('name'):item['venue']=str(loc['name'])[:300]
            structured.append(item)
        except (ValueError,TypeError,KeyError):continue
    unique={json.dumps(v,sort_keys=True,ensure_ascii=False):v for v in structured}
    if len(unique)==1:values=next(iter(unique.values()));evidence.append('JSON-LD Event.startDate')
    elif len(unique)>1:return dict(values={},url=url,evidence=['Несколько событий в JSON-LD — нужна проверка'],review=True)
    if not values.get('dates'):
        found=[]
        for m in re.finditer(r'\b(\d{1,2})\s+('+'|'.join(MONTHS)+r')\s+(20\d{2})\b',text,re.I):
            try:found.append(date(int(m[3]),MONTHS[m[2].lower()],int(m[1])).isoformat())
            except ValueError:pass
        for m in re.finditer(r'\b(\d{2})[./](\d{2})[./](20\d{2})\b',text):
            try:found.append(date(int(m[3]),int(m[2]),int(m[1])).isoformat())
            except ValueError:pass
        if len(set(found))==1:values['dates']=sorted(set(found));evidence.append('Одна явная дата с годом в тексте')
        elif len(set(found))>1:return dict(values={},url=url,evidence=['Несколько дат в тексте — нужна проверка'],review=True)
    if not values.get('dates'):return dict(values={},url=url,evidence=['Нет однозначной даты с годом'],review=True)
    if not values.get('time'):
        ranges=set(re.findall(r'\b([0-2]\d:[0-5]\d)\s*[–—-]\s*([0-2]\d:[0-5]\d)\b',text))
        ranges={x for x in ranges if int(x[0][:2])<24 and int(x[1][:2])<24}
        if len(ranges)==1:values['time']='–'.join(next(iter(ranges)));evidence.append('Единственный интервал времени')
    if re.search(r'(?:формат\s*[:—-]\s*онлайн|^онлайн(?:[ \t]*[·:—-]?[ \t]*webex)?$)',text,re.I|re.M):values['format']='online'
    for key,pattern in [('city',r'(?:^|\n)Город\s*:\s*([^\n]{2,150})'),('venue',r'(?:^|\n)(?:Место проведения|Площадка)\s*:\s*([^\n]{2,250})')]:
        matches=set(re.findall(pattern,text,re.I))
        if len(matches)==1:values.setdefault(key,next(iter(matches)))
    zone=set(re.findall(r'UTC\s*([+-]\d{1,2}(?::\d{2})?)',text,re.I))
    if len(zone)==1:values.setdefault('timezone','UTC'+next(iter(zone)))
    return dict(values=values,url=url,evidence=evidence,review=False)

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):raise ValueError('Перенаправление лендинга требует проверки')

def fetch(url):
    parsed=urlsplit(url)
    if parsed.scheme!='https' or not re.fullmatch(r'[a-z0-9-]+\.selzy\.space',parsed.hostname or '') or parsed.port not in (None,443) or parsed.username or parsed.password:raise ValueError('Разрешены только публичные лендинги Selzy Space')
    req=urllib.request.Request(url,headers={'User-Agent':'ABRIS-Event-Schedule/1.0'})
    with urllib.request.build_opener(NoRedirect()).open(req,timeout=8) as r:
        raw=r.read(2_000_001)
        if len(raw)>2_000_000:raise ValueError('Слишком большой лендинг')
        return raw.decode(r.headers.get_content_charset() or 'utf8',errors='replace')

def refresh(store,force=False):
    with store.db() as db:
        pages=[dict(r) for r in db.execute('SELECT p.event_id,p.url,s.checked_at FROM landing_pages p LEFT JOIN event_schedules s ON s.event_id=p.event_id WHERE p.present=1 AND p.published=1 AND p.url IS NOT NULL')]
    result=dict(checked=0,changed=0,review=0,failed=0)
    for p in pages:
        if not force and p['checked_at'] and (datetime.now(timezone.utc)-datetime.fromisoformat(p['checked_at'])).total_seconds()<1800:continue
        eid=p['event_id'];stamp=utcnow()
        try:
            parsed=extract(fetch(p['url']),p['url']);result['checked']+=1
            if parsed['review']:result['review']+=1
            with store.db() as db:
                old=db.execute('SELECT * FROM event_schedules WHERE event_id=?',(eid,)).fetchone();old_auto=json.loads(old['extracted']) if old else {};manual=json.loads(old['manual']) if old else {}
                if not parsed['values']:
                    db.execute('INSERT INTO event_schedules(event_id,checked_at,error) VALUES(?,?,?) ON CONFLICT(event_id) DO UPDATE SET checked_at=excluded.checked_at,error=excluded.error',(eid,stamp,'; '.join(parsed['evidence'])))
                    continue
                if old_auto.get('values')!=parsed['values']:
                    result['changed']+=1
                    db.execute('INSERT INTO event_schedule_history(event_id,at,source,payload) VALUES(?,?,?,?)',(eid,stamp,'public_landing',json.dumps(parsed,ensure_ascii=False)))
                db.execute('INSERT INTO event_schedules(event_id,extracted,checked_at,error) VALUES(?,?,?,NULL) ON CONFLICT(event_id) DO UPDATE SET extracted=excluded.extracted,checked_at=excluded.checked_at,error=NULL',(eid,json.dumps(parsed,ensure_ascii=False),stamp))
                current=db.execute('SELECT dates FROM events WHERE id=?',(eid,)).fetchone()
                if 'dates' not in manual and current and (not json.loads(current[0]) or old_auto.get('values',{}).get('dates')==json.loads(current[0])):
                    db.execute('UPDATE events SET dates=? WHERE id=?',(json.dumps(parsed['values']['dates']),eid))
        except Exception:
            result['failed']+=1
            with store.db() as db:db.execute('INSERT INTO event_schedules(event_id,checked_at,error) VALUES(?,?,?) ON CONFLICT(event_id) DO UPDATE SET checked_at=excluded.checked_at,error=excluded.error',(eid,stamp,'Лендинг недоступен; сохранены прежние данные'))
    return result

def calendar(store):
    with store.db() as db:
        rows=[]
        for e in db.execute('SELECT id,title,vendor,dates,landing FROM events WHERE enabled=1'):
            schedule=read(db,e['id'])
            if schedule:rows.append(dict(id=e['id'],title=e['title'],vendor=e['vendor'],landing=e['landing'],schedule=schedule))
    return dict(events=sorted(rows,key=lambda r:((r['schedule'].get('dates') or r['schedule'].get('date_candidates') or ['9999'])[0],r['title'])))
