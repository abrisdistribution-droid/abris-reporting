"""Auditable operational reporting, historical base snapshots and verified backups."""
import json,sqlite3,re,hashlib,os,threading
from pathlib import Path
from datetime import datetime,timezone,timedelta
from integration import utcnow,IntegrationError
from contextlib import closing

SCHEMA='''
CREATE TABLE IF NOT EXISTS base_snapshots(at TEXT PRIMARY KEY,total INTEGER NOT NULL,sendable INTEGER,engaged INTEGER,click_active INTEGER,payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sync_progress(run_id INTEGER PRIMARY KEY,phase TEXT NOT NULL,done INTEGER NOT NULL,total INTEGER NOT NULL,heartbeat TEXT NOT NULL,detail TEXT);
CREATE TABLE IF NOT EXISTS event_goals(event_id TEXT PRIMARY KEY,registrations INTEGER,attendance INTEGER,leads INTEGER,source_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS outcomes(event_id TEXT NOT NULL,email TEXT NOT NULL,stage TEXT NOT NULL,source TEXT NOT NULL,source_at TEXT NOT NULL,PRIMARY KEY(event_id,email,stage));
CREATE TABLE IF NOT EXISTS outcome_imports(event_id TEXT PRIMARY KEY,source_at TEXT NOT NULL,row_count INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS outcome_stage_imports(event_id TEXT NOT NULL,stage TEXT NOT NULL,source_at TEXT NOT NULL,PRIMARY KEY(event_id,stage));
CREATE TABLE IF NOT EXISTS registration_attribution(event_id TEXT NOT NULL,email TEXT NOT NULL,source TEXT NOT NULL,medium TEXT,campaign TEXT,content TEXT,evidence TEXT NOT NULL,source_at TEXT NOT NULL,PRIMARY KEY(event_id,email));
CREATE TABLE IF NOT EXISTS audit_log(id INTEGER PRIMARY KEY,at TEXT NOT NULL,action TEXT NOT NULL,object_id TEXT,detail TEXT);
'''

def date(value):
    if not value:return None
    try:
        d=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        return d.replace(tzinfo=timezone.utc) if not d.tzinfo else d.astimezone(timezone.utc)
    except (ValueError,TypeError):return None

def snapshot_counts(rows,at=None):
    now=date(at or utcnow());cutoff=now-timedelta(days=90);unique={};unknown=0;without_email=0
    for row in rows:
        email=str(row.get('email') or '').strip().casefold()
        if not email:
            without_email+=1
            continue
        if '@' not in email:raise IntegrationError('В экспорте базы есть некорректный email; прежний снимок сохранен')
        unique[email]=row
    if not unique:raise IntegrationError('В экспорте базы нет email; прежний снимок сохранен')
    sendable=engaged=click_active=0
    fields=set().union(*(r.keys() for r in unique.values())) if unique else set()
    has_activity=all(k in fields for k in ('email_last_read_at','email_last_clicked_at'))
    has_status=all(k in fields for k in ('email_status','contact_status','email_availability'))
    status_counts={}
    for row in unique.values():
        status=str(row.get('email_status') or '').casefold();contact=str(row.get('contact_status') or '').casefold();available=str(row.get('email_availability') or '').casefold()
        status_counts[status or 'unknown']=status_counts.get(status or 'unknown',0)+1
        if status not in ('new','active','invited','activation_requested','inactive','unsubscribed','blocked'):unknown+=1
        if has_status and status in ('active','new') and contact=='active' and available=='available':sendable+=1
        read=date(row.get('email_last_read_at'));click=date(row.get('email_last_clicked_at'))
        if click and cutoff<=click<=now:click_active+=1
        if any(v and cutoff<=v<=now for v in (read,click)):engaged+=1
    return dict(at=now.isoformat(timespec='seconds'),total=len(unique),sendable=sendable if has_status else None,engaged=engaged if has_activity else None,click_active=click_active if has_activity else None,without_email=without_email,fields_available=sorted(fields),unknown_statuses=unknown,status_counts=status_counts,activity_days=90,scope='Уникальные email всего аккаунта Selzy; записи без email исключены. Не сумма списков. Тестовые контакты отдельно не исключаются.')

class Operations:
    def __init__(self,store):
        self.store=store
        self.backup_lock=threading.Lock()
        with store.db() as db:db.executescript(SCHEMA)

    def audit(self,action,object_id='',detail=''):
        with self.store.db() as db:db.execute('INSERT INTO audit_log(at,action,object_id,detail) VALUES(?,?,?,?)',(utcnow(),action,str(object_id),str(detail)[:500]))

    def progress(self,run_id,phase,done=0,total=0,detail=''):
        with self.store.db() as db:db.execute('INSERT OR REPLACE INTO sync_progress VALUES(?,?,?,?,?,?)',(run_id,phase,done,total,utcnow(),detail[:120]))

    def snapshot(self,rows,at=None):
        payload=snapshot_counts(rows,at)
        with self.store.db() as db:
            db.execute('INSERT OR REPLACE INTO base_snapshots VALUES(?,?,?,?,?,?)',(payload['at'],payload['total'],payload['sendable'],payload['engaged'],payload['click_active'],json.dumps(payload,ensure_ascii=False)))
            db.execute("INSERT OR REPLACE INTO meta VALUES('base_snapshot_attempt',?)",(json.dumps(dict(at=utcnow(),error=None)),))
        return payload

    def snapshot_due(self):
        with self.store.db() as db:r=db.execute('SELECT at FROM base_snapshots ORDER BY at DESC LIMIT 1').fetchone()
        return not r or (datetime.now(timezone.utc)-date(r[0])).total_seconds()>=3600

    def base(self):
        with self.store.db() as db:
            history=[dict(r) for r in db.execute('SELECT at,total,sendable,engaged,click_active FROM base_snapshots ORDER BY at')]
            attempt=db.execute("SELECT value FROM meta WHERE key='base_snapshot_attempt'").fetchone()
        latest=history[-1] if history else None
        out=dict(latest=latest,history=history[-2000:],attempt=json.loads(attempt[0]) if attempt else None,activity_days=90,definition='Active Database %: уникальные email с открытием или кликом за последние 90 дней / все email аккаунта. Открытия могут включать автоматические события. Click Active % — только клики.',scope='Весь аккаунт Selzy; тестовые контакты не исключаются; тестовые кампании исключены из почтовой статистики отдельно.',growth={})
        for days in (1,7,30):
            target=date(latest['at'])-timedelta(days=days) if latest else None
            candidates=[r for r in history if target and date(r['at'])<=target]
            baseline=candidates[-1] if candidates else None
            # A baseline older than 48 hours from its target is not a matching-period comparison.
            if baseline and (target-date(baseline['at'])).total_seconds()>172800:baseline=None
            out['growth'][str(days)]=dict(rate=(latest['total']-baseline['total'])/baseline['total']*100 if baseline and baseline['total'] else None,net=latest['total']-baseline['total'] if baseline else None,baseline=baseline['at'] if baseline else None)
        if latest:
            latest['active_pct']=latest['engaged']/latest['total']*100 if latest['engaged'] is not None and latest['total'] else None
            latest['click_active_pct']=latest['click_active']/latest['total']*100 if latest['click_active'] is not None and latest['total'] else None
            latest['sendable_pct']=latest['sendable']/latest['total']*100 if latest['sendable'] is not None and latest['total'] else None
        return out

    def require_event(self,db,event_id):
        if not isinstance(event_id,str) or not db.execute('SELECT 1 FROM events WHERE id=?',(event_id,)).fetchone():raise ValueError('Выберите существующее мероприятие')

    def goals(self,event_id,values):
        if not isinstance(values,dict) or set(values)-{'registrations','attendance','leads'}:raise ValueError('Неверные поля плана')
        for v in values.values():
            if v is not None and (type(v)!=int or not 0<=v<=1000000):raise ValueError('План: целое число от 0 до 1000000 или null')
        with self.store.db() as db:
            self.require_event(db,event_id)
            old=db.execute('SELECT * FROM event_goals WHERE event_id=?',(event_id,)).fetchone();data=dict(old) if old else dict(registrations=None,attendance=None,leads=None);data.update(values)
            db.execute('INSERT OR REPLACE INTO event_goals VALUES(?,?,?,?,?)',(event_id,data['registrations'],data['attendance'],data['leads'],utcnow()))
        self.audit('goals_saved',event_id)

    def import_outcomes(self,event_id,rows,stages=None):
        if not isinstance(rows,list) or len(rows)>10000:raise ValueError('Ожидается не более 10000 строк')
        normalized=set()
        for r in rows:
            if not isinstance(r,dict):raise ValueError('Неверная строка')
            email=str(r.get('email') or '').strip().casefold();stage=str(r.get('stage') or '').strip().lower()
            if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email) or stage not in ('attended','lead','deal'):raise ValueError('Нужны email и stage: attended, lead или deal')
            normalized.add((email,stage))
        supplied={stage for _,stage in normalized}
        if stages is None:stages=sorted(supplied)
        if not isinstance(stages,list) or not stages or set(stages)-{'attended','lead','deal'} or supplied-set(stages):raise ValueError('Укажите подтвержденные стадии: attended, lead, deal. Пустой импорт требует явного выбора стадий.')
        with self.store.db() as db:
            self.require_event(db,event_id)
            for stage in set(stages):
                db.execute('DELETE FROM outcomes WHERE event_id=? AND stage=?',(event_id,stage))
                db.execute('INSERT OR REPLACE INTO outcome_stage_imports VALUES(?,?,?)',(event_id,stage,utcnow()))
            for email,stage in normalized:db.execute('INSERT INTO outcomes VALUES(?,?,?,?,?)',(event_id,email,stage,'owner_csv',utcnow()))
            db.execute('INSERT OR REPLACE INTO outcome_imports VALUES(?,?,?)',(event_id,utcnow(),len(normalized)))
        self.audit('outcomes_imported',event_id,'rows='+str(len(normalized)));return len(normalized)

    def import_attribution(self,event_id,rows):
        if not isinstance(rows,list) or len(rows)>10000:raise ValueError('Не более 10000 строк')
        normalized={}
        for r in rows:
            if not isinstance(r,dict):raise ValueError('Неверная строка')
            email=str(r.get('email') or '').strip().casefold();source=str(r.get('utm_source') or r.get('source') or '').strip()
            if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email) or not source or len(source)>100:raise ValueError('У каждой строки нужны email и source/utm_source')
            parts=[str(r.get(k) or '').strip() for k in ('utm_medium','utm_campaign','utm_content')]
            if any(len(v)>200 for v in parts):raise ValueError('UTM: не более 200 символов')
            item=(source,*parts)
            if email in normalized and normalized[email]!=item:raise ValueError('Один email имеет разные источники; сначала выберите правило атрибуции')
            normalized[email]=item
        with self.store.db() as db:
            self.require_event(db,event_id)
            registered={r[0] for r in db.execute('SELECT email FROM memberships WHERE active=1 AND list_id IN (SELECT value FROM json_each((SELECT registration_lists FROM events WHERE id=?)))',(event_id,))}
            if set(normalized)-registered:raise ValueError('В файле есть email, не зарегистрированные на выбранное мероприятие')
            for email,item in normalized.items():db.execute('INSERT OR REPLACE INTO registration_attribution VALUES(?,?,?,?,?,?,?,?)',(event_id,email,*item,'owner_verified_csv',utcnow()))
        self.audit('attribution_imported',event_id,'rows='+str(len(normalized)));return len(normalized)

    def enrich_event(self,db,e,selected):
        goal=db.execute('SELECT * FROM event_goals WHERE event_id=?',(e['id'],)).fetchone();e['goal']=dict(goal) if goal else None
        marker=db.execute('SELECT * FROM outcome_imports WHERE event_id=?',(e['id'],)).fetchone();emails={c['email'] for c in selected}
        stages={r['stage']:r['source_at'] for r in db.execute('SELECT stage,source_at FROM outcome_stage_imports WHERE event_id=?',(e['id'],))}
        counts={stage:{r[0] for r in db.execute('SELECT email FROM outcomes WHERE event_id=? AND stage=?',(e['id'],stage))} for stage in ('attended','lead','deal')}
        e['outcomes']=dict(imported_at=marker['source_at'] if marker else None,confirmed_stages=stages,leads=len(counts['lead']&emails) if 'lead' in stages else None,deals=len(counts['deal']&emails) if 'deal' in stages else None,attendance=len(counts['attended']&emails) if 'attended' in stages else None,outside_registration=len(set.union(*counts.values())-emails) if marker else None)
        old_at=e.get('attendance_import',{}).get('source_at') if e.get('attendance_import') else None
        if e['registrations'] is None:
            for k in ('leads','deals','attendance'):e['outcomes'][k]=None
        if 'attended' in stages and (not old_at or stages['attended']>=old_at):e['attended']=e['outcomes']['attendance']
        target=goal['registrations'] if goal else None
        e['goal_progress']=dict(target=target,actual=e['registrations'],pct=e['registrations']/target*100 if target and e['registrations'] is not None else None,remaining=max(0,target-e['registrations']) if target is not None and e['registrations'] is not None else None)

    def relative(self,event_ids,day):
        if type(day)!=int or not -365<=day<=30:raise ValueError('День относительно события: от -365 до 30')
        out=[]
        for event_id in event_ids:
            data=self.store.report({'event':event_id},with_contacts=True)['events']
            if not data:raise ValueError('Мероприятие не найдено')
            e=data[0];anchor=min(e['dates']) if e['dates'] else None
            if not anchor:out.append(dict(id=event_id,title=e['title'],anchor=None,count=None,reason='Дата мероприятия не задана'));continue
            cutoff=(datetime.fromisoformat(anchor).date()+timedelta(days=day)).isoformat();observed=(datetime.now(timezone.utc)+timedelta(hours=5)).date().isoformat()
            if cutoff>observed:out.append(dict(id=event_id,title=e['title'],anchor=anchor,cutoff=cutoff,count=None,reason='Этот день еще не наступил'));continue
            known_count=sum(bool(c.get('registration_day') and c['registration_day']<=cutoff) for c in e['contacts']) if e['registrations'] is not None else None
            count=known_count if not e['unknown_registration_dates'] else None
            out.append(dict(id=event_id,title=e['title'],anchor=anchor,cutoff=cutoff,count=count,known_count=known_count,unknown_dates=e['unknown_registration_dates'],reason='Текущий состав регистраций по фактической дате; удаленные регистрации не восстановлены'))
        return dict(day=day,events=out)

    def status(self):
        report=self.store.report();issues=[];now=datetime.now(timezone.utc)
        with self.store.db() as db:
            progress=db.execute('SELECT * FROM sync_progress ORDER BY run_id DESC LIMIT 1').fetchone()
            audit=[dict(r) for r in db.execute('SELECT at,action,object_id,detail FROM audit_log ORDER BY id DESC LIMIT 30')]
            backup=db.execute("SELECT value FROM meta WHERE key='backup_status'").fetchone()
        for e in report['events']:
            if not e['landing']:continue
            if e['stale']:issues.append(dict(severity='error',event=e['title'],message='Регистрации требуют обновления',action='sync'))
            if not e['dates']:issues.append(dict(severity='warning',event=e['title'],message='Не задана дата мероприятия',action='admin'))
            if not e.get('goal'):issues.append(dict(severity='info',event=e['title'],message='План регистрации не задан',action='admin'))
            if e['registrations'] and sum(r['count'] for r in e['sources'] if r['name']=='Не указан'):issues.append(dict(severity='warning',event=e['title'],message='Есть регистрации без подтвержденного источника',action='sources'))
            if e['scenarios']:issues.append(dict(severity='warning',event=e['title'],message='Почтовые счетчики сценариев — XLSX, не автоматический API',action='scenarios'))
        current=report['sync'];p=dict(progress) if progress else None
        stalled=bool(current and current['status']=='running' and p and (now-date(p['heartbeat'])).total_seconds()>600)
        if stalled:issues.insert(0,dict(severity='error',event='Синхронизация',message='Нет прогресса больше 10 минут',action='sync'))
        if backup:
            saved=json.loads(backup[0])
            if saved.get('error') or not saved.get('remote',{}).get('verified'):issues.append(dict(severity='error',event='Резервные копии',message='Внешняя резервная копия не подтверждена',action='operations'))
        return dict(progress=p,run=current,stalled=stalled,issues=issues,backup=json.loads(backup[0]) if backup else None,audit=audit,base=self.base())

    def backup(self,force=False):
        with self.backup_lock:return self._backup(force)

    def _backup(self,force=False):
        folder=self.store.path.parent/'backups';folder.mkdir(exist_ok=True)
        day=datetime.now(timezone.utc).strftime('%Y-%m-%d');target=folder/('reporting-'+day+'.sqlite3')
        if target.exists() and not force:
            status=self.backup_status()
            if status and status.get('sha256') and not status.get('error'):return self.remote_backup(target,status)
        temp=folder/('reporting-'+day+'.tmp')
        with closing(sqlite3.connect(self.store.path)) as src,closing(sqlite3.connect(temp)) as dst:src.backup(dst)
        try:
            with closing(sqlite3.connect(temp)) as db:
                for name in ('sessions','login_attempts','user_sessions','reporting_users'):
                    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(name,)).fetchone():db.execute('DELETE FROM '+name)
                db.execute("DELETE FROM meta WHERE key IN ('access_signature','attribution_ingress_hash')");db.commit();db.execute('VACUUM')
                check=db.execute('PRAGMA integrity_check').fetchone()[0]
                if check!='ok':raise ValueError('Проверка целостности резервной копии не пройдена')
                counts={name:db.execute('SELECT COUNT(*) FROM '+name).fetchone()[0] for name in ('events','memberships','observations')}
            # Restore test in independent in-memory database; auth data has been stripped.
            with closing(sqlite3.connect(temp)) as saved,closing(sqlite3.connect(':memory:')) as restored:
                saved.backup(restored)
                if restored.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('Проверка восстановления не пройдена')
                if any(restored.execute('SELECT COUNT(*) FROM '+name).fetchone()[0]!=n for name,n in counts.items()):raise ValueError('Число записей после восстановления отличается')
            digest=hashlib.sha256(temp.read_bytes()).hexdigest();os.replace(temp,target)
            status=dict(at=utcnow(),file=target.name,sha256=digest,bytes=target.stat().st_size,integrity='ok',restore_test='ok',counts=counts,retention_days=14,scope='Тот же постоянный том /data; экспортируйте копию отдельно от сервера',error=None)
            for old in folder.glob('reporting-????-??-??.sqlite3'):
                if old!=target and (datetime.now(timezone.utc)-datetime.fromtimestamp(old.stat().st_mtime,timezone.utc)).days>14:old.unlink()
        except Exception:
            temp.unlink(missing_ok=True);status=dict(at=utcnow(),error='Не удалось проверить резервную копию')
        with self.store.db() as db:db.execute("INSERT OR REPLACE INTO meta VALUES('backup_status',?)",(json.dumps(status),))
        return self.remote_backup(target,status) if not status.get('error') else status

    def remote_backup(self,target,status):
        from remote_backup import upload
        status['remote']=upload(target,status['sha256'],status.get('remote'))
        status['scope']='Проверенная копия на томе /data; внешняя копия в приватном Railway S3' if status['remote'].get('verified') else 'Копия на томе /data. '+status['remote'].get('error','')
        with self.store.db() as db:db.execute("INSERT OR REPLACE INTO meta VALUES('backup_status',?)",(json.dumps(status),))
        return status

    def backup_status(self):
        with self.store.db() as db:r=db.execute("SELECT value FROM meta WHERE key='backup_status'").fetchone()
        return json.loads(r[0]) if r else None
