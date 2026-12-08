"""Versioned roadmap catalogue. Never substitutes spreadsheet results for Selzy facts."""
import json, hashlib, re
from urllib.parse import urlsplit
from integration import utcnow

def in_scope(row):
    quarter=str(row.get('quarter') or '').strip().upper()
    if quarter:return quarter=='Q4'
    return bool(re.match(r'^2026-(10|11|12)-\d{2}$',str(row.get('date') or '')))

def init(store):
    with store.db() as db:
        db.executescript('''CREATE TABLE IF NOT EXISTS roadmap_rows(id TEXT PRIMARY KEY,payload TEXT NOT NULL,present INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS roadmap_imports(id INTEGER PRIMARY KEY,at TEXT NOT NULL,digest TEXT NOT NULL,summary TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS roadmap_links(event_id TEXT NOT NULL,row_id TEXT NOT NULL,PRIMARY KEY(event_id,row_id));''')

def host(url):
    try:return urlsplit(url or '').hostname
    except ValueError:return None

def import_snapshot(store,body):
    rows=body.get('rows');files=body.get('files')
    if not isinstance(rows,list) or not rows or len(rows)>5000 or not isinstance(files,list) or len(files)!=7:raise ValueError('Нужен полный снимок семи roadmap-файлов')
    if any(not isinstance(r,dict) or not r.get('id') or not r.get('title') or len(json.dumps(r))>30000 for r in rows):raise ValueError('Неверные строки roadmap')
    current={r['id']:r for r in rows}
    if len(current)!=len(rows):raise ValueError('Повторные ID строк roadmap')
    if body.get('scope')=='Q4':
        if any(type(f.get('source_rows')) is not int or f['source_rows']<1 or f.get('rows')!=sum(r.get('file')==f.get('name') for r in rows) for f in files):raise ValueError('Не все файлы прочитаны')
        if not all(in_scope(r) for r in rows):raise ValueError('Разрешён только Q4')
    elif set(r.get('file') for r in rows)!=set(f['name'] for f in files):raise ValueError('Не все файлы прочитаны')
    rows=[r for r in rows if in_scope(r)];current={r['id']:r for r in rows}
    digest=hashlib.sha256(json.dumps(rows,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    init(store)
    with store.db() as db:
        old={r['id']:json.loads(r['payload']) for r in db.execute('SELECT * FROM roadmap_rows WHERE present=1') if in_scope(json.loads(r['payload']))}
        added=[k for k in current if k not in old];removed=[k for k in old if k not in current]
        changed=[dict(id=k,fields=[f for f in set(current[k])|set(old[k]) if current[k].get(f)!=old[k].get(f)]) for k in current if k in old and current[k]!=old[k]]
        summary=dict(scope='Q4',total=len(rows),added=len(added),changed=len(changed),removed=len(removed),added_ids=added,removed_ids=removed,changes=changed,files=files)
        db.execute('UPDATE roadmap_rows SET present=0')
        for k,r in current.items():db.execute('INSERT INTO roadmap_rows VALUES(?,?,1) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload,present=1',(k,json.dumps(r,ensure_ascii=False)))
        # Exact public URL is evidence; vendor/title similarity alone is not.
        for e in db.execute('SELECT id,landing FROM events').fetchall():
            matches=[r for r in rows if host(r.get('registration_url')) and host(r['registration_url'])==host(e['landing'])]
            if len(matches)==1:db.execute('INSERT OR IGNORE INTO roadmap_links VALUES(?,?)',(e['id'],matches[0]['id']))
        db.execute('INSERT INTO roadmap_imports(at,digest,summary) VALUES(?,?,?)',(utcnow(),digest,json.dumps(summary,ensure_ascii=False)))
    return summary

def report(store):
    init(store)
    with store.db() as db:
        links={}
        for r in db.execute('SELECT * FROM roadmap_links'):links.setdefault(r['row_id'],[]).append(r['event_id'])
        states={r['key'].removeprefix('roadmap_work:'):r['value'] for r in db.execute("SELECT * FROM meta WHERE key LIKE 'roadmap_work:%'")}
        rows=[dict(**json.loads(r['payload']),present=bool(r['present']),event_ids=links.get(r['id'],[])) for r in db.execute('SELECT * FROM roadmap_rows')]
        for r in rows:
            status=str(r.get('status') or '').strip().casefold()
            r['work_state']=states.get(r['id']) or ('done' if status in ('complete','completed','canceled','cancelled') else 'working' if r['event_ids'] else 'planned')
            kind=str(r.get('activity_type') or '').strip().casefold()
            r['format']='offline' if kind=='offline event' else 'online' if kind=='online event' else None
        history=[dict(at=r['at'],**json.loads(r['summary'])) for r in db.execute('SELECT * FROM roadmap_imports ORDER BY id DESC LIMIT 20')]
    return dict(scope='Q4',rows=[r for r in rows if in_scope(r)],history=history,last_check=history[0] if history else None)

def link(store,event_id,row_ids,note=''):
    init(store)
    with store.db() as db:
        if not db.execute('SELECT 1 FROM events WHERE id=?',(event_id,)).fetchone():raise ValueError('Мероприятие не найдено')
        if not isinstance(row_ids,list) or len(row_ids)>30 or len(set(row_ids))!=len(row_ids) or not isinstance(note,str) or len(note)>1500 or not row_ids and not note:raise ValueError('Выберите строки roadmap или укажите результат сверки')
        for rid in row_ids:
            if not db.execute('SELECT 1 FROM roadmap_rows WHERE id=?',(rid,)).fetchone():raise ValueError('Строка roadmap не найдена')
        db.execute('DELETE FROM roadmap_links WHERE event_id=?',(event_id,))
        for rid in row_ids:db.execute('INSERT INTO roadmap_links VALUES(?,?)',(event_id,rid))
        if note:db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',('roadmap_review:'+event_id,note))

def set_work_state(store,row_id,state):
    if state not in ('planned','working','done'):raise ValueError('Неизвестный этап работы')
    with store.db() as db:
        r=db.execute('SELECT * FROM roadmap_rows WHERE id=? AND present=1',(row_id,)).fetchone()
        if not r or not in_scope(json.loads(r['payload'])):raise ValueError('Строка Q4 не найдена')
        if state=='planned' and db.execute('SELECT 1 FROM roadmap_links WHERE row_id=?',(row_id,)).fetchone():raise ValueError('Ивент уже связан с рабочим мероприятием')
        db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',('roadmap_work:'+row_id,state))
