"""WSGI application: read-only share links, separate owner controls, periodic sync."""
import csv, hashlib, hmac, io, json, mimetypes, os, secrets, threading, time, re
from pathlib import Path
from urllib.parse import parse_qs
from http.cookies import SimpleCookie
from model import Store, Collector, ROOT, email_key, excluded_test_campaign
from integration import Selzy, utcnow
from password_auth import password_valid,login_html
from accounts import Accounts, TEAM_ROLES
from people import collect_people, external_email

DATA_DIR=Path(os.getenv('DATA_DIR',str(ROOT/'data')))
store=Store(DATA_DIR/'reporting.sqlite3')
accounts=Accounts(store)
VIEW_TOKEN=os.getenv('REPORT_VIEW_TOKEN','');ADMIN_TOKEN=os.getenv('REPORT_ADMIN_TOKEN','')
PASSWORD_HASH=os.getenv('REPORT_PASSWORD_HASH','')
OWNER_ONLY=os.getenv('REPORT_OWNER_ONLY')=='1'
if OWNER_ONLY and not PASSWORD_HASH:
    raise RuntimeError('REPORT_OWNER_ONLY requires REPORT_PASSWORD_HASH')
INTERVAL=max(300,min(3600,int(os.getenv('SYNC_INTERVAL_SECONDS','900'))))
collector=Collector(store,Selzy(os.environ['SELZY_API_KEY'])) if os.getenv('SELZY_API_KEY') else None
wake=threading.Event()
with store.db() as db:
    db.execute('CREATE TABLE IF NOT EXISTS login_attempts(client TEXT NOT NULL,attempted_at REAL NOT NULL)')
    access_settings=VIEW_TOKEN+'\n'+ADMIN_TOKEN+'\n'+PASSWORD_HASH
    if OWNER_ONLY:access_settings+='\nowner-only'
    signature=hashlib.sha256(access_settings.encode()).hexdigest()
    previous=db.execute("SELECT value FROM meta WHERE key='access_signature'").fetchone()
    if previous and previous[0]!=signature:db.execute('DELETE FROM sessions')
    db.execute("INSERT OR REPLACE INTO meta VALUES('access_signature',?)",(signature,))
    db.execute("UPDATE runs SET status='interrupted',finished_at=?,summary=? WHERE status='running'",(utcnow(),json.dumps({'error':'Процесс перезапущен; ожидается новая синхронизация'},ensure_ascii=False)))

def loop():
    while True:
        started=time.monotonic()
        if collector:
            try:collector.run()
            except Exception:pass  # Detailed sanitized state is persisted in runs by Collector.
        with store.db() as db:r=db.execute("SELECT value FROM meta WHERE key='sync_interval'").fetchone()
        seconds=int(r[0]) if r else INTERVAL
        wake.wait(max(1,seconds-(time.monotonic()-started)));wake.clear()
if os.getenv('NO_AUTOSYNC')!='1':threading.Thread(target=loop,name='selzy-sync',daemon=True).start()

class HTTPError(Exception):
    def __init__(self,status,message):self.status=status;self.message=message

def session(environ):
    try:
        cookie=SimpleCookie();cookie.load(environ.get('HTTP_COOKIE',''));token=cookie.get('abris_report_session')
        if not token:return None
        key=hashlib.sha256(token.value.encode()).hexdigest()
        with store.db() as db:r=db.execute('SELECT role,csrf FROM sessions WHERE token_hash=? AND expires_at>?',(key,time.time())).fetchone()
        return dict(r) if r and (r['role'] in TEAM_ROLES | {'admin'} or (not OWNER_ONLY and r['role']=='viewer')) else None
    except Exception:return None

def new_session(role):
    token=secrets.token_urlsafe(32);csrf=secrets.token_urlsafe(24)
    with store.db() as db:
        db.execute('DELETE FROM sessions WHERE expires_at<?',(time.time(),))
        db.execute('INSERT INTO sessions VALUES(?,?,?,?)',(hashlib.sha256(token.encode()).hexdigest(),role,csrf,time.time()+12*3600))
    secure='; Secure' if os.getenv('ALLOW_HTTP_LOCAL')!='1' else ''
    return ('Set-Cookie','abris_report_session='+token+'; Path=/; HttpOnly; SameSite=Lax; Max-Age=43200'+secure)

def login_page(error='',status=200,owner_token=''):
    nonce=secrets.token_urlsafe(32)
    secure='; Secure' if os.getenv('ALLOW_HTTP_LOCAL')!='1' else ''
    return status,'text/html; charset=utf-8',login_html(nonce,owner_token,error,owner_only=OWNER_ONLY),[('Set-Cookie','abris_login_csrf='+nonce+'; Path=/; HttpOnly; SameSite=Strict; Max-Age=1800'+secure)]

def login(environ):
    if not PASSWORD_HASH:raise HTTPError(403,'Вход по паролю не настроен')
    from urllib.parse import urlsplit
    origin=environ.get('HTTP_ORIGIN')
    if origin and urlsplit(origin).netloc!=environ.get('HTTP_HOST',''):raise HTTPError(403,'Источник запроса не разрешен')
    length=int(environ.get('CONTENT_LENGTH') or 0)
    if length<=0 or length>4096:raise HTTPError(400,'Неверный запрос входа')
    raw=environ['wsgi.input'].read(length)
    if 'application/json' in environ.get('CONTENT_TYPE',''):
        try:body=json.loads(raw)
        except (ValueError,UnicodeError):raise HTTPError(400,'Неверный запрос входа')
    else:
        if 'application/x-www-form-urlencoded' not in environ.get('CONTENT_TYPE',''):raise HTTPError(415,'Неверный формат входа')
        body={k:v[0] for k,v in parse_qs(raw.decode('utf-8')).items() if v}
    if not isinstance(body,dict):raise HTTPError(400,'Неверный запрос входа')
    cookie=SimpleCookie();cookie.load(environ.get('HTTP_COOKIE',''));nonce=cookie.get('abris_login_csrf');provided=body.get('csrf')
    if not nonce or not isinstance(provided,str) or not provided or not hmac.compare_digest(nonce.value,provided):raise HTTPError(403,'Обновите страницу входа')
    client=hashlib.sha256((environ.get('REMOTE_ADDR') or 'unknown').encode()).hexdigest()
    now=time.time()
    with store.db() as db:
        db.execute('DELETE FROM login_attempts WHERE attempted_at<?',(now-900,))
        if db.execute('SELECT COUNT(*) FROM login_attempts WHERE client=?',(client,)).fetchone()[0]>=15:return login_page('Слишком много попыток. Повторите через 15 минут.',429)
        db.execute('INSERT INTO login_attempts VALUES(?,?)',(client,now))
    owner=body.get('owner_token','')
    if not isinstance(owner,str):owner=''
    valid_owner=bool(owner and ADMIN_TOKEN and hmac.compare_digest(owner,ADMIN_TOKEN))
    username=body.get('username','')
    if OWNER_ONLY and owner:raise HTTPError(403,'Вход по ссылке отключен')
    if username:
        uid=accounts.verify(username,body.get('password',''))
        if not uid:return login_page('Неверный логин или пароль.',401)
        if owner:raise HTTPError(403,'Персональный доступ предоставляет только просмотр')
        with store.db() as db:role=db.execute('SELECT role FROM reporting_users WHERE id=?',(uid,)).fetchone()[0]
        if role not in TEAM_ROLES and (OWNER_ONLY or role!='viewer'):return login_page('Неверный логин или пароль.',401)
        cookie=new_session(role)
        if not accounts.attach(cookie,uid):return login_page('Неверный логин или пароль.',401)
        with store.db() as db:db.execute('DELETE FROM login_attempts WHERE client=?',(client,))
        store.ops.audit('viewer_login',uid)
        return 303,'text/plain; charset=utf-8',b'',[('Location','/'),cookie]
    if not password_valid(body.get('password',''),PASSWORD_HASH):return login_page('Неверный пароль.',401,owner if valid_owner else '')
    if owner and not valid_owner:raise HTTPError(403,'Ссылка владельца недействительна')
    with store.db() as db:db.execute('DELETE FROM login_attempts WHERE client=?',(client,))
    return 303,'text/plain; charset=utf-8',b'',[('Location','/'),new_session('admin' if OWNER_ONLY or valid_owner else 'viewer')]

def read_json(environ):
    length=int(environ.get('CONTENT_LENGTH') or 0)
    if length>2_000_000:raise HTTPError(413,'Слишком большой запрос')
    if 'application/json' not in environ.get('CONTENT_TYPE',''):raise HTTPError(415,'Ожидается JSON')
    try:
        value=json.loads(environ['wsgi.input'].read(length))
        if not isinstance(value,dict):raise ValueError('Ожидается объект JSON')
        return value
    except (ValueError,UnicodeError):raise HTTPError(400,'Неверный JSON')

def json_response(value,status=200,headers=None):return status,'application/json; charset=utf-8',json.dumps(value,ensure_ascii=False).encode(),headers or []

def authorize_write(environ,s):
    if not s or s['role']!='admin':raise HTTPError(403,'Только владелец может изменять настройки')
    if not hmac.compare_digest(environ.get('HTTP_X_CSRF_TOKEN',''),s['csrf']):raise HTTPError(403,'Неверный CSRF-токен')
    origin=environ.get('HTTP_ORIGIN')
    if origin:
        from urllib.parse import urlsplit
        if urlsplit(origin).netloc!=environ.get('HTTP_HOST',''):raise HTTPError(403,'Источник запроса не разрешен')

def route(environ):
    path=environ.get('PATH_INFO','/');method=environ.get('REQUEST_METHOD','GET');s=session(environ)
    if path=='/health':return json_response({'status':'ok','version':'1.0'})
    if path=='/integrations/registration-attribution' and method=='POST':
        from inbound import receive
        try:return json_response(receive(store,environ))
        except PermissionError as e:raise HTTPError(401,str(e))
    if path=='/login' and method=='POST':return login(environ)
    if method=='GET' and (path.startswith('/r/') or path.startswith('/manage/')):
        if OWNER_ONLY:raise HTTPError(404,'Ссылка недействительна')
        parts=path.split('/');candidate=parts[-1];admin=path.startswith('/manage/');expected=ADMIN_TOKEN if admin else VIEW_TOKEN
        if not expected or not re.fullmatch(r'[A-Za-z0-9_-]{32,200}',candidate) or not hmac.compare_digest(candidate,expected):raise HTTPError(404,'Ссылка недействительна')
        if PASSWORD_HASH:
            if s and (not admin or s['role']=='admin'):return 303,'text/plain; charset=utf-8',b'',[('Location','/')]
            return login_page(owner_token=candidate if admin else '')
        return 303,'text/plain; charset=utf-8',b'', [('Location','/'),new_session('admin' if admin else 'viewer')]
    if path.startswith('/static/') and method=='GET':
        name=path.removeprefix('/static/')
        if name not in {'schedule.js','app.js','metrics.js','sources.js','operations.js','accounts.js','overview.js','performance.js','commercial.js','style.css','logo.png'}:raise HTTPError(404,'Не найдено')
        target=ROOT/'static'/name
        return 200,mimetypes.guess_type(name)[0] or 'application/octet-stream',target.read_bytes(),[]
    if not s:
        if path.startswith('/api/'):raise HTTPError(401,'Нужна ссылка доступа к отчету')
        if PASSWORD_HASH:
            if method=='GET' and path in ('/','/login'):return login_page()
            raise HTTPError(404,'Не найдено')
        return 401,'text/html; charset=utf-8','<!doctype html><html lang="ru"><meta charset="utf-8"><h1>ABRIS · Отчетность</h1><p>Откройте ссылку доступа.</p></html>'.encode(),[]
    if path=='/logout' and method=='POST':
        from urllib.parse import urlsplit
        origin=environ.get('HTTP_ORIGIN','')
        if not hmac.compare_digest(environ.get('HTTP_X_CSRF_TOKEN',''),s['csrf']) or (origin and urlsplit(origin).netloc!=environ.get('HTTP_HOST','')):raise HTTPError(403,'Запрос выхода не разрешен')
        cookie=SimpleCookie();cookie.load(environ.get('HTTP_COOKIE',''))
        with store.db() as db:db.execute('DELETE FROM sessions WHERE token_hash=?',(hashlib.sha256(cookie['abris_report_session'].value.encode()).hexdigest(),))
        return json_response({'logged_out':True},headers=[('Set-Cookie','abris_report_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0'+('; Secure' if os.getenv('ALLOW_HTTP_LOCAL')!='1' else ''))])
    if path=='/' and method=='GET':
        page='commercial.html' if s['role']=='commercial' else 'index.html'
        return 200,'text/html; charset=utf-8',(ROOT/'static'/page).read_bytes(),[]
    if method=='GET' and path=='/api/session':return json_response(dict(role=s['role'],csrf=s['csrf']))
    filters={k:v[0] for k,v in parse_qs(environ.get('QUERY_STRING','')).items() if v}
    if method=='GET' and path=='/api/event-calendar':
        from event_schedule import calendar
        return json_response(calendar(store))
    if method=='GET' and path=='/api/commercial' and s['role'] in {'admin','commercial'}:
        return json_response(store.commercial(filters.get('event','')))
    if s['role']=='commercial':raise HTTPError(403,'Доступ только к регистрациям мероприятий')
    if method=='GET' and path=='/api/operations':
        value=store.ops.status()
        if s['role']!='admin':value.pop('audit',None)
        return json_response(value)
    if method=='GET' and path=='/api/database':return json_response(store.ops.base())
    if method=='GET' and path=='/api/templates':
        kind=filters.get('kind')
        templates={'outcomes':'email;stage\r\nperson@example.org;attended\r\nperson@example.org;lead\r\n','attribution':'email;source;utm_medium;utm_campaign;utm_content\r\nperson@example.org;telegram;messenger;event_id;post_1\r\n','attendance':'email;attended_at\r\nperson@example.org;2026-10-21T09:00:00Z\r\n'}
        if kind not in templates:raise HTTPError(400,'Неизвестный шаблон')
        return 200,'text/csv; charset=utf-8',b'\xef\xbb\xbf'+templates[kind].encode(),[('Content-Disposition','attachment; filename="abris-'+kind+'-template.csv"')]
    if method=='GET' and path=='/api/admin/users':
        if s['role']!='admin':raise HTTPError(403,'Только владелец')
        return json_response({'users':accounts.list()})
    if method=='GET' and path=='/api/relative':
        try:day=int(filters.get('day','-7'))
        except ValueError:raise HTTPError(400,'Неверный день сравнения')
        ids=filters.get('events','').split(',')
        if not 1<=len(ids)<=2 or any(not x for x in ids):raise HTTPError(400,'Выберите одно или два мероприятия')
        return json_response(store.ops.relative(ids,day))
    if method=='GET' and path=='/api/admin/backup':
        if s['role']!='admin':raise HTTPError(403,'Только владелец')
        status=store.ops.backup_status()
        if not status or status.get('error') or not re.fullmatch(r'reporting-\d{4}-\d{2}-\d{2}\.sqlite3',status.get('file','')):raise HTTPError(404,'Проверенная копия пока не создана')
        target=DATA_DIR/'backups'/status['file']
        if not target.exists():raise HTTPError(404,'Копия не найдена')
        store.ops.audit('backup_downloaded',status['file'])
        return 200,'application/octet-stream',target.read_bytes(),[('Content-Disposition','attachment; filename="'+status['file']+'"')]
    if method=='GET' and path=='/api/event-report':
        from event_report import render_event_report
        data=store.report({'event':filters.get('event','')})
        if len(data['events'])!=1:raise HTTPError(400,'Выберите мероприятие')
        return 200,'text/html; charset=utf-8',render_event_report(data['events'][0],data['generated_at']),[]
    if method=='GET' and path=='/api/mail-analytics':
        from mail_analytics import report
        return json_response(report(store,filters))
    if method=='GET' and path in ('/api/marketing','/api/marketing.csv','/api/marketing-print'):
        from marketing import report,export_csv,print_report
        data=report(store,filters)
        if path.endswith('-print'):
            return 200,'text/html; charset=utf-8',print_report(data),[]
        if path.endswith('.csv'):
            return 200,'text/csv; charset=utf-8',export_csv(data),[('Content-Disposition','attachment; filename="abris-marketing.csv"')]
        return json_response(data)
    if method=='GET' and path=='/api/roadmap':
        from roadmap import report
        return json_response(report(store))
    if method=='GET' and path=='/api/report':
        from landings import landing_order
        report=store.report(filters)
        report['events'].sort(key=landing_order)
        with store.db() as db:interval=db.execute("SELECT value FROM meta WHERE key='sync_interval'").fetchone()
        report['interval_seconds']=int(interval[0]) if interval else INTERVAL
        report['sync_configured']=bool(collector)
        return json_response(report)
    if method=='GET' and path=='/api/campaigns':
        with store.db() as db:
            from mail_classification import context
            test_ctx=context(db)
            rows=[dict(metadata=json.loads(r['metadata']),stats=json.loads(r['stats']) if r['stats'] else None,stats_at=r['stats_at'],delivery=store.delivery_fields(db,r['id'],json.loads(r['stats']).get('sent',0)) if r['stats'] else {}) for r in db.execute('SELECT * FROM campaigns ORDER BY id DESC')]
        excluded=sum(excluded_test_campaign(r['metadata'],test_ctx) for r in rows)
        return json_response({'campaigns':[r for r in rows if not excluded_test_campaign(r['metadata'],test_ctx)],'excluded_test_campaigns':excluded,'exclusion_rule':{'description':'Подтверждённые тестовые аудитории, явные тестовые названия и ручные отметки; смешанные аудитории и размер отправки не являются основанием','manual_override':True}})
    if method=='GET' and path=='/api/registrations':
        if not filters.get('event'):raise HTTPError(400,'Выберите мероприятие')
        data=store.report(filters,with_contacts=True)
        return json_response(data)
    if method=='GET' and path in ('/api/people','/api/people.csv'):
        people_filters={k:v for k,v in filters.items() if k in ('event','vendor','country','source','from','to','event_from','event_to','q')}
        people_filters['scope']='reporting'
        data=store.report(people_filters,with_contacts=True)
        all_people=collect_people(data['events'],include_internal=True)
        external_people=collect_people(data['events'])
        if path=='/api/people':
            people=external_people if filters.get('external_only')=='1' else all_people
            return json_response({'people':people,'count':len(people),'registrations':sum(len(p['events']) for p in people),'external_count':len(external_people),'external_registrations':sum(len(p['events']) for p in external_people),'incomplete_events':sum(e['registrations'] is None for e in data['events']),'generated_at':data['generated_at']})
        people=external_people
        buffer=io.StringIO(newline='');writer=csv.writer(buffer,delimiter=';')
        writer.writerow(['Email','Имена','Телефоны','Компании','Должности','Страны','Selzy ID','Статусы email','Мероприятия','Даты регистрации UTC','Источники','ID списков','UTM medium','UTM campaign','UTM content','Основание источника','В общей базе приглашений'])
        def cell(v):
            v=str(v or '')
            return "'"+v if v and v[0] in '=+-@\t\r' else v
        for person in people:
            writer.writerow([cell(v) for v in (person['email'], ' | '.join(person['names']), ' | '.join(person['phones']), ' | '.join(person['companies']), ' | '.join(person['job_titles']), ' | '.join(person['countries']), ' | '.join(person['selzy_ids']), ' | '.join(person['email_statuses']), ' | '.join(e['title'] for e in person['events']), ' | '.join(str(e['registered_at'] or '') for e in person['events']), ' | '.join(str(e['source'] or '') for e in person['events']), ' | '.join(','.join(map(str,e['list_ids'])) for e in person['events']), ' | '.join(str(e['utm_medium'] or '') for e in person['events']), ' | '.join(str(e['utm_campaign'] or '') for e in person['events']), ' | '.join(str(e['utm_content'] or '') for e in person['events']), ' | '.join(str(e['source_evidence'] or '') for e in person['events']), ' | '.join(str(e['in_invitation_base']) if e['in_invitation_base'] is not None else '' for e in person['events']))])
        return 200,'text/csv; charset=utf-8',b'\xef\xbb\xbf'+buffer.getvalue().encode(),[('Content-Disposition','attachment; filename="abris-people.csv"')]
    if method=='GET' and path=='/api/observations':return json_response(store.observations(filters.get('event','')))
    if method=='GET' and path=='/api/registrations.csv':
        if not filters.get('event'):raise HTTPError(400,'Выберите мероприятие')
        data=store.report(filters,with_contacts=True);buffer=io.StringIO(newline='');writer=csv.writer(buffer,delimiter=';');writer.writerow(['Мероприятие','Email','Имя','Телефон','Компания','Должность','Дата регистрации UTC','Источник','Списки Selzy'])
        def cell(v):
            v=str(v or '')
            return "'"+v if v and v[0] in '=+-@\t\r' else v
        for e in data['events']:
            for c in e['contacts']:
                if external_email(c.get('email')):writer.writerow([cell(x) for x in [e['title'],c['email'],c['name'],c.get('phone',''),c['company'],c['job_title'],c['registered_at'],c['source'],','.join(map(str,c['list_ids']))]])
        return 200,'text/csv; charset=utf-8',b'\xef\xbb\xbf'+buffer.getvalue().encode(),[('Content-Disposition','attachment; filename="abris-registrations.csv"')]
    if method=='GET' and path=='/api/admin/config':
        if s['role']!='admin':raise HTTPError(403,'Только владелец')
        with store.db() as db:
            lists=[dict(r) for r in db.execute('SELECT id,title,present FROM lists ORDER BY title')]
            campaigns=[dict(id=r['id'],subject=json.loads(r['metadata'])['subject']) for r in db.execute('SELECT id,metadata FROM campaigns ORDER BY id DESC')]
            scenarios=[dict(id=r['id'],name=json.loads(r['payload'])['name']) for r in db.execute('SELECT id,payload FROM scenarios')]
        with store.db() as db:setting=db.execute("SELECT value FROM meta WHERE key='sync_interval'").fetchone()
        return json_response(dict(events=store.report()['events'],lists=lists,campaigns=campaigns,scenarios=scenarios,interval=int(setting[0]) if setting else INTERVAL,collector_configured=bool(collector)))
    if method=='POST':
        authorize_write(environ,s)
        if path=='/api/admin/scenario-xlsx':
            length=int(environ.get('CONTENT_LENGTH') or 0)
            if length<1 or length>2_000_000:raise HTTPError(413,'XLSX должен быть не больше 2 МБ')
            from urllib.parse import unquote
            period=unquote(environ.get('HTTP_X_REPORT_PERIOD',''))
            if not period or len(period)>100:raise HTTPError(400,'Укажите период выгрузки')
            name=unquote(environ.get('HTTP_X_SCENARIO_NAME','')).strip()
            if len(name)>300:raise HTTPError(400,'Слишком длинное название сценария')
            try:count=store.import_scenario(environ.get('HTTP_X_SCENARIO_ID',''),environ['wsgi.input'].read(length),period,name)
            except Exception as e:raise HTTPError(400,str(e)[:150] if isinstance(e,ValueError) else 'Не удалось прочитать XLSX')
            return json_response({'blocks':count})
        body=read_json(environ)
        if path=='/api/admin/event-schedule':
            from event_schedule import save_manual
            save_manual(store,body.get('event'),body.get('values'))
            return json_response({'saved':True})
        if path=='/api/admin/event-schedule-refresh':
            from event_schedule import refresh
            return json_response(refresh(store,force=True))
        if path=='/api/admin/mail-classification':
            from marketing import classify
            return json_response(classify(store,body))
        if path=='/api/admin/landing-catalog':
            result=store.landings.import_catalog(body.get('pages'),body.get('total'),body.get('published_total'))
            return json_response(result)
        if path=='/api/admin/integration-token':
            from inbound import issue_token
            return json_response({'token':issue_token(store),'endpoint':'/integrations/registration-attribution'})
        if path=='/api/admin/users':
            role=body.get('role','viewer')
            if OWNER_ONLY and (not isinstance(role,str) or role not in TEAM_ROLES):raise HTTPError(403,'Выберите Commercial или Marketing')
            return json_response(accounts.create(body.get('login'),role),201)
        if path=='/api/admin/users/disable':
            accounts.disable(body.get('id'));return json_response({'disabled':True})
        if path=='/api/admin/goals':
            store.ops.goals(body.get('event'),body.get('values'));return json_response({'saved':True})
        if path=='/api/admin/outcomes':return json_response({'saved':store.ops.import_outcomes(body.get('event'),body.get('rows'),body.get('stages'))})
        if path=='/api/admin/attribution':return json_response({'saved':store.ops.import_attribution(body.get('event'),body.get('rows'))})
        if path=='/api/admin/backup':
            result=store.ops.backup(force=True);store.ops.audit('backup_created');return json_response(result,200 if not result.get('error') else 503)
        if path=='/api/admin/roadmap':
            from roadmap import import_snapshot
            result=import_snapshot(store,body);store.ops.audit('roadmap_import',detail=json.dumps({k:result[k] for k in ('total','added','changed','removed')}));return json_response(result)
        if path=='/api/admin/roadmap-work':
            from roadmap import set_work_state
            set_work_state(store,body.get('row'),body.get('state'));return json_response({'saved':True})
        if path=='/api/admin/roadmap-link':
            from roadmap import link
            link(store,body.get('event'),body.get('rows'),body.get('note',''));return json_response({'saved':True})
        if path=='/api/admin/sync':
            if not collector:raise HTTPError(503,'Не настроен SELZY_API_KEY')
            wake.set();return json_response({'queued':True},202)
        if path=='/api/admin/event':
            event_id=body.pop('id',None)
            for key in ('registration_lists','invitation_lists','campaign_ids'):
                if key in body and (not isinstance(body[key],list) or any(not isinstance(x,int) or x<1 for x in body[key])):raise HTTPError(400,'ID должны быть положительными числами')
            for key in ('dates','scenario_ids'):
                if key in body and (not isinstance(body[key],list) or any(not isinstance(x,str) or len(x)>100 for x in body[key])):raise HTTPError(400,'Неверный формат списка')
            if 'dates' in body and any(not re.fullmatch(r'\d{4}-\d{2}-\d{2}',x) for x in body['dates']):raise HTTPError(400,'Дата должна быть YYYY-MM-DD')
            for key in ('title','vendor','landing'):
                if key in body and body[key] is not None and (not isinstance(body[key],str) or len(body[key])>500):raise HTTPError(400,'Недопустимое значение поля')
            if body.get('landing'):
                from urllib.parse import urlsplit
                if urlsplit(body['landing']).scheme not in ('http','https'):raise HTTPError(400,'Адрес лендинга должен начинаться с https://')
            store.update_event(event_id,body);return json_response({'saved':True})
        if path=='/api/admin/attendance':return json_response({'saved':store.save_attendance(body.get('event'),body.get('rows',[]))})
        if path=='/api/admin/interval':
            seconds=body.get('seconds')
            if type(seconds) is not int or seconds not in (300,900,1800,3600):raise HTTPError(400,'Допустимы интервалы 5, 15, 30 или 60 минут')
            with store.db() as db:db.execute("INSERT OR REPLACE INTO meta VALUES('sync_interval',?)",(str(seconds),))
            wake.set();return json_response({'seconds':seconds})
        raise HTTPError(404,'Не найдено')
    raise HTTPError(404,'Не найдено')

def application(environ,start_response):
    try:status,mime,body,extra=route(environ)
    except HTTPError as e:status,mime,body,extra=json_response({'error':e.message},e.status)
    except ValueError as e:status,mime,body,extra=json_response({'error':str(e)[:200]},400)
    except Exception:status,mime,body,extra=json_response({'error':'Внутренняя ошибка сервера'},500)
    phrases={200:'OK',201:'Created',202:'Accepted',303:'See Other',400:'Bad Request',401:'Unauthorized',403:'Forbidden',404:'Not Found',413:'Payload Too Large',415:'Unsupported Media Type',429:'Too Many Requests',500:'Internal Server Error',503:'Service Unavailable'}
    # Compress large report payloads; browsers transparently decode them.
    import gzip
    encodings=[part.strip().lower() for part in environ.get('HTTP_ACCEPT_ENCODING','').split(',')]
    accepts_gzip=any(part.split(';')[0].strip()=='gzip' and not re.search(r';\s*q=0(?:\.0*)?$',part) for part in encodings)
    if accepts_gzip and len(body)>2048 and (mime.startswith('application/json') or 'javascript' in mime or mime.startswith('text/css')):
        body=gzip.compress(body,compresslevel=4);extra=extra+[('Content-Encoding','gzip'),('Vary','Accept-Encoding')]
    headers=[('Content-Type',mime),('Content-Length',str(len(body))),('Cache-Control','no-store, private'),('X-Content-Type-Options','nosniff'),('X-Frame-Options','DENY'),('Referrer-Policy','same-origin'),('X-Robots-Tag','noindex, nofollow, noarchive'),('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"),('Permissions-Policy','camera=(), microphone=(), geolocation=()')]+extra
    if os.getenv('ALLOW_HTTP_LOCAL')!='1':headers.append(('Strict-Transport-Security','max-age=31536000'))
    start_response(str(status)+' '+phrases.get(status,'Error'),headers);return [body]

if __name__=='__main__':
    from wsgiref.simple_server import make_server,WSGIRequestHandler
    from socketserver import ThreadingMixIn
    from wsgiref.simple_server import WSGIServer
    class QuietHandler(WSGIRequestHandler):
        def log_message(self,*args):pass
    class ThreadingServer(ThreadingMixIn,WSGIServer):daemon_threads=True
    with make_server('127.0.0.1',int(os.getenv('PORT','8765')),application,ThreadingServer,QuietHandler) as server:server.serve_forever()

