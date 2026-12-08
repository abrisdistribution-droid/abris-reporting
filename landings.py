"""Authoritative landing catalogue, imported from the authenticated Selzy UI."""
import json,re
from datetime import datetime,timezone
from urllib.parse import urlsplit
from integration import utcnow

SCHEMA='''CREATE TABLE IF NOT EXISTS landing_pages(page_id INTEGER PRIMARY KEY,event_id TEXT NOT NULL,title TEXT NOT NULL,url TEXT,published INTEGER NOT NULL,checked_at TEXT NOT NULL,present INTEGER NOT NULL DEFAULT 1);'''

REGISTRATION_MARKER=re.compile(r'(?<![^\W_])(?:регистрация|registration|registered(?:\s+list)?|регистрации\s*$)(?![^\W_])',re.I)

def registration_title(value):
    value=re.sub(r'^\s*регистрация\s+на\s+', '', str(value), flags=re.I)
    return REGISTRATION_MARKER.sub(' ',value).strip(' ·|:—–-_/()[]')

def name_key(value):
    return re.sub(r'[^\w]|_','',registration_title(value)).casefold()

def registration_keys(value):
    """Allow a registration list's trailing region when the landing omits it."""
    title=registration_title(value)
    keys={name_key(title)}
    without_region=re.sub(r'\s+(?:UZ|MN|KZ|KR|УЗ|МН|КЗ|КР)$','',title,flags=re.I)
    if without_region!=title:keys.add(name_key(without_region))
    return keys- {''}

def landing_order(event):
    page = event.get('landing_page')
    if page:
        return (0 if page['present'] else 2, -page['page_id'])
    return (1, 0)

class Landings:
    def __init__(self,store):
        self.store=store
        with store.db() as db:db.executescript(SCHEMA)

    def import_catalog(self,pages,total,published_total):
        if not isinstance(pages,list) or type(total) is not int or not 1<=total<=1000 or len(pages)!=total:raise ValueError('Нужен полный каталог с количеством страниц Selzy')
        if type(published_total) is not int or not 0<=published_total<=total:raise ValueError('Неверное количество опубликованных страниц')
        normalized=[];seen=set()
        for p in pages:
            if not isinstance(p,dict) or type(p.get('page_id')) is not int or p['page_id']<1 or p['page_id'] in seen:raise ValueError('Неверный или повторный ID страницы')
            seen.add(p['page_id']);title=p.get('title');url=p.get('url');published=p.get('published')
            if not isinstance(title,str) or not title.strip() or len(title)>500 or type(published) is not bool:raise ValueError('Нужны название и подтвержденный статус публикации')
            if url is not None:
                if not isinstance(url,str) or len(url)>1000:raise ValueError('Неверный URL')
                parsed=urlsplit(url)
                if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password:raise ValueError('Нужен публичный HTTPS-адрес страницы')
            if published and not url:raise ValueError('У опубликованной страницы должен быть адрес')
            normalized.append(dict(page_id=p['page_id'],title=title.strip(),url=url,published=published))
        if sum(p['published'] for p in normalized)!=published_total:raise ValueError('Количество опубликованных страниц не совпадает с Selzy')
        from model import ROOT,vendor_of
        seed={p['page_id']:p['id'] for p in json.loads((ROOT/'landing_catalog.json').read_text(encoding='utf-8'))}
        at=utcnow();created=0
        with self.store.db() as db:
            events=[dict(r) for r in db.execute('SELECT * FROM events')]
            lists=[dict(r) for r in db.execute('SELECT * FROM lists WHERE present=1')]
            db.execute('UPDATE landing_pages SET present=0')
            for p in normalized:
                old=db.execute('SELECT * FROM landing_pages WHERE page_id=?',(p['page_id'],)).fetchone()
                eid=old['event_id'] if old else seed.get(p['page_id'])
                if not eid:
                    candidates=[e for e in events if (p['url'] and e['landing'] and e['landing'].rstrip('/')==p['url'].rstrip('/')) or name_key(e['title'])==name_key(p['title'])]
                    if len(candidates)==1:eid=candidates[0]['id']
                matches=[l['id'] for l in lists if name_key(p['title']) in registration_keys(l['title']) and REGISTRATION_MARKER.search(l['title'])]
                event=next((e for e in events if e['id']==eid),None)
                if not event and len(matches)==1:
                    candidates=[e for e in events if matches[0] in json.loads(e['registration_lists'])]
                    if len(candidates)==1:event=candidates[0];eid=event['id']
                url=p['url'] or (old['url'] if old else None) or (event['landing'] if event else None)
                if event:
                    db.execute('UPDATE events SET landing=? WHERE id=?',(url,eid))
                    if not json.loads(event['registration_lists']) and len(matches)==1:
                        db.execute('UPDATE events SET registration_lists=? WHERE id=?',(json.dumps(matches),eid))
                        # A list discovered before its landing has a placeholder event.
                        # Keep it for audit, but do not show the same registration twice.
                        db.execute("UPDATE events SET enabled=0 WHERE id!=? AND metadata_source='registration_list_suffix' AND registration_lists=? AND dates='[]' AND landing IS NULL",(eid,json.dumps(matches)))
                else:
                    eid='selzy-landing-'+str(p['page_id']);created+=1
                    self.store.upsert_event(db,dict(id=eid,title=p['title'],vendor=vendor_of(p['title']),dates=[],registration_lists=matches if len(matches)==1 else [],scenario_ids=[],campaign_ids=[],landing=url,metadata_source='landing_catalog'))
                db.execute('INSERT INTO landing_pages VALUES(?,?,?,?,?,?,1) ON CONFLICT(page_id) DO UPDATE SET event_id=excluded.event_id,title=excluded.title,url=excluded.url,published=excluded.published,checked_at=excluded.checked_at,present=1',(p['page_id'],eid,p['title'],url,int(p['published']),at))
            db.execute("INSERT OR REPLACE INTO meta VALUES('landing_catalog_sync',?)",(json.dumps(dict(at=at,total=total,published=published_total,source='selzy_catalog_ui')),))
        self.store.ops.audit('landing_catalog_synced',detail='total='+str(total)+' published='+str(published_total))
        return dict(total=total,published=published_total,disabled=total-published_total,created=created,checked_at=at)

    @staticmethod
    def event_status(db,event_id):
        row=db.execute('SELECT * FROM landing_pages WHERE event_id=? ORDER BY present DESC, page_id DESC LIMIT 1',(event_id,)).fetchone()
        if not row:return None
        p=dict(row);p['state']=('active' if p['published'] else 'disabled') if p['present'] else 'unknown'
        p['stale']=(datetime.now(timezone.utc)-datetime.fromisoformat(p['checked_at'])).total_seconds()>2700
        p['source']='selzy_catalog_ui';return p
