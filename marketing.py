"""Period reporting. API launches and undated XLSX facts never share a KPI total."""
import csv, io, json, re
from datetime import date, datetime, timedelta, timezone
from mail_analytics import report as inventory, totals, group_campaigns, METRICS
from integration import utcnow
from event_identity import match_event,event_vendor,vendors

TYPES = dict(invitation='Приглашение', reminder='Напоминание', confirmation='Подтверждение регистрации',
             followup='Материалы / Follow-up', survey='Опрос', information='Информационная',
             price='Прайс-лист', product='Продуктовая / Вендорская', service='Сервисное уведомление', other='Другое')
TESTS = dict(working='Рабочая', test='Тестовая', unclassified='Требует классификации')
FORMULAS = dict(delivery_rate='Доставлено / отправлено × 100%', open_rate='read_unique / доставлено × 100%',
                ctr='clicked_unique / доставлено × 100%', ctor='clicked_unique / read_unique × 100%',
                unsubscribe_rate='Отписки / доставлено × 100%', spam_rate='Жалобы / доставлено × 100%', bounce_rate='Подтверждённые возвраты доставки (hard + soft) / отправлено × 100%')
from pathlib import Path
CONFIRMED_GROUPS=json.loads((Path(__file__).parent/'mail_campaign_groups.json').read_text(encoding='utf8'))
VERIFIED_MAIL_DATES=json.loads((Path(__file__).parent/'mail_event_dates.json').read_text(encoding='utf8'))
REVIEWED_MAIL_TYPES={
 **{f'api:{cid}':'invitation' for cid in (328784160,328784156,328784144,328768956,328768528,
     328751264,328750900,328746480,328743920,328740976,328740968,328739752)},
 'api:328771952':'product','api:328755872':'information'}

def sent_local(value):
    """Use the same UTC+5 clock as the dashboard and date filter in exports."""
    return (datetime.fromisoformat(value.replace('Z','+00:00')).astimezone(timezone(timedelta(hours=5))).strftime('%d.%m.%Y, %H:%M')) if value else None

def inferred_type(title):
    for pattern, value in [(r'прайс|price.?list','price'), (r'follow.?up|материал|запис[ьи]|презентаци','followup'),
                           (r'опрос|обратн.*связ|survey|feedback','survey'),
                           (r'подтвержд|вы зарегистрированы|confirmation','confirmation'),
                           (r'напомин|remind|начало через','reminder'), (r'приглаш|invitation|invite|регистрация открыта','invitation'),
                           (r'сервисн|уведомлен|notification','service'), (r'новост|дайджест|newsletter','information'),
                           (r'продукт|product|мониторы\s+hp\b','product')]:
        if re.search(pattern, title, re.I): return value
    return 'other'

def safe_count(value):
    return value if type(value) is int and value >= 0 else None

def measures(rows):
    """Strict totals plus paired-subset rates; a missing denominator never becomes zero."""
    out = totals(rows)
    out['rates'] = {}
    for label, numerator, denominator in [('delivery_rate','delivered','sent'), ('open_rate','opened','delivered'),
                                         ('ctr','clicked','delivered'), ('ctor','clicked','opened'),
                                         ('unsubscribe_rate','unsubscribed','delivered'), ('spam_rate','spam','delivered'), ('bounce_rate','bounced','sent')]:
        paired = [r for r in rows if safe_count(r.get(numerator)) is not None and safe_count(r.get(denominator)) is not None]
        n = sum(r[numerator] for r in paired); d = sum(r[denominator] for r in paired)
        out['rates'][label] = dict(value=n/d*100 if d else None, known=len(paired), total=len(rows),
                                   numerator=n if paired else None, denominator=d if paired else None,
                                   partial=len(paired)!=len(rows), formula=FORMULAS[label])
        out[label] = n/d*100 if d and len(paired)==len(rows) else None
    return out

def period(filters, now):
    today=(datetime.fromisoformat(now)+timedelta(hours=5)).date()
    preset=filters.get('period','30')
    if preset=='custom':
        start=filters.get('from','');end=filters.get('to','')
        try:
            if date.fromisoformat(start).isoformat()!=start or date.fromisoformat(end).isoformat()!=end or start>end: raise ValueError()
        except (ValueError,TypeError): raise ValueError('Укажите корректные даты начала и окончания периода')
    else:
        if preset not in ('today','7','30','month'): raise ValueError('Неизвестный период')
        end=today.isoformat();start=(today.replace(day=1) if preset=='month' else today-timedelta(days={'today':0,'7':6,'30':29}[preset])).isoformat()
    return dict(start=start,end=end,timezone='UTC+5',preset=preset)

def _source_rows(store):
    events=store.report(with_contacts=True,include_tests=True)['events']
    data=inventory(store,{'include_tests':True},events=events,compute_windows=False)
    for event in events:event['vendor']=event_vendor(event)
    event_map={e['id']:e for e in events}
    from mail_classification import context,classify as test_classify
    with store.db() as db:
        test_ctx=context(db)
        overrides={r['source_key']:json.loads(r['payload']) for r in db.execute('SELECT * FROM mail_classifications')}
        metadata={str(r['id']):json.loads(r['metadata']) for r in db.execute('SELECT id,metadata FROM campaigns')}
        list_names={str(r['id']):r['title'] for r in db.execute('SELECT id,title FROM lists')}
    rows=[]
    for raw in data['rows']:
        row=dict(raw); key=row['key']; manual=overrides.get(key,{})
        meta=metadata.get(row['id'],{}) if row['kind']=='api' else {}
        list_title=list_names.get(str(meta.get('list_id','')),'')
        test,reason=test_classify(meta,test_ctx,key,title=row['title'],scenario=row.get('scenario_name') or '')
        row['test_reason']=reason
        row.update(list_id=meta.get('list_id'),list_title=list_title)
        row.update(communication_type=inferred_type(row['title']),test_status=test,campaign_group=None)
        if key in REVIEWED_MAIL_TYPES:row['communication_type']=REVIEWED_MAIL_TYPES[key]
        if row['kind']=='api':
            for group_id,group in CONFIRMED_GROUPS.items():
                if row['id'] in {str(v) for v in group['campaign_ids']}:row.update(campaign_group=group_id,group_title=group['title'])
        row.update(manual)
        if 'event_ids' in manual: row['binding']='owner_verified'
        elif row['kind']=='api' or not row['event_ids']:
            from model import date_local
            matched=match_event(row['title'],events,date_local(row['sent_at']) if row['sent_at'] else None)
            if matched:row.update(event_ids=[matched],binding='unique_event_name')
        if 'event_ids' not in manual and row['kind']=='api' and not row['event_ids']:
            registrations=[e['id'] for e in events if str(meta.get('list_id')) in {str(x) for x in e['registration_lists']}]
            if len(registrations)==1:
                row.update(event_ids=registrations,binding='exact_registration_list')
        bound=[event_map[x] for x in row['event_ids'] if x in event_map]
        row['events']=[dict(id=e['id'],title=e['title'],start_date=min(e['dates']) if e['dates'] else None,
                           dates=e['dates'],registrations=e['registrations'],registration_lists=e['registration_lists'],registration_archive=e.get('registration_archive',False)) for e in bound]
        row['event_start']=min((e['start_date'] for e in row['events'] if e['start_date']),default=None)
        verified_date=VERIFIED_MAIL_DATES.get(key)
        if not row['event_start'] and verified_date:
            row['event_start']=verified_date['dates'][0]
            row['event_dates']=verified_date['dates']
            row['event_date_source']=verified_date['source']
        row['vendors']=sorted({v for e in bound for v in (vendors(e['title']) or ([e['vendor']] if e['vendor']!='Не указан' else []))}) or vendors(row['title'])
        # Countries come only from owner-confirmed event regions, never from an email address/title.
        row['countries']=sorted({v for e in bound for v in e.get('regions',[]) if v not in ('Все регионы','Все страны')})
        row['classification_source']='manual' if manual else 'suggested'
        row['metrics_semantics']='unique_per_launch' if row['kind']=='api' else 'xlsx_status_counts_uniqueness_unverified'
        row['issues']=[]
        from model import vendor_of
        suggested_vendor=vendor_of(row['title'])
        if bound and suggested_vendor!='Не указан' and row['vendors'] and not any(suggested_vendor in v for v in row['vendors']):
            row['issues'].append('Проверить связь: вендор темы '+suggested_vendor+' отличается от вендора мероприятия')
        for metric in METRICS: row[metric]=safe_count(row.get(metric))
        for a,b in [('delivered','sent'),('opened','delivered'),('clicked','delivered')]:
            if row[a] is not None and row[b] is not None and row[a]>row[b]: row['issues'].append(a+' > '+b)
        if row.get('campaign_group') and row['kind']!='api': row['campaign_group']=None
        row['rates']=measures([row])['rates'] if row['kind']=='api' else {}
        rows.append(row)
    return rows,events,data['stages']

# Cache expensive contact assembly; DB/WAL and evidence changes invalidate immediately.
import threading,copy,time
from collections import OrderedDict
_source_cache=OrderedDict()
_source_lock=threading.Lock()
def source_rows(store):
    paths=[Path(store.path),Path(str(store.path)+'-wal'),Path(__file__).with_name('test_audiences.json'),Path(__file__).with_name('test_recipient_evidence.json')]
    signature=tuple((str(p.resolve()),p.stat().st_mtime_ns,p.stat().st_size) if p.exists() else (str(p),None,None) for p in paths)
    with _source_lock:
        found=_source_cache.get(signature)
        if found and time.monotonic()-found[0]<30:return copy.deepcopy(found[1])
        value=_source_rows(store)
        _source_cache[signature]=(time.monotonic(),value)
        while len(_source_cache)>2:_source_cache.popitem(last=False)
        return copy.deepcopy(value)

def report(store, filters=None, now=None):
    from model import date_local
    f=filters or {}; now=now or utcnow(); p=period(f,now)
    for field, values in [('kind',('','api','scenario')),('tests',('working','without','test','all','unclassified')),
                          ('binding',('','linked','unlinked'))]:
        if f.get(field, 'without' if field=='tests' else '') not in values: raise ValueError('Неизвестный фильтр '+field)
    if f.get('type') and f['type'] not in TYPES: raise ValueError('Неизвестный тип коммуникации')
    all_rows,events,stages=source_rows(store); selected=[];history=[]; undated=[]
    def matches(r, test_filter=True):
        if f.get('kind') and r['kind']!=f['kind']: return False
        if f.get('event') and f['event'] not in r['event_ids']: return False
        if f.get('vendor') and f['vendor'] not in r['vendors']: return False
        if f.get('country') and f['country'] not in r['countries']: return False
        if f.get('type') and r['communication_type']!=f['type']: return False
        if f.get('binding') and bool(r['event_ids'])!=(f['binding']=='linked'): return False
        if f.get('q','').casefold() not in r['title'].casefold(): return False
        tests=f.get('tests','without')
        return not test_filter or tests=='all' or tests=='without' and r['test_status']!='test' or tests==r['test_status']
    pending=0
    for r in all_rows:
        day=date_local(r['sent_at']) if r['sent_at'] else None
        in_period=r['kind']=='api' and day and p['start']<=day<=p['end']
        if matches(r,False) and in_period and r['test_status']=='unclassified': pending+=1
        if not matches(r): continue
        if r['kind']=='scenario': history.append(r)
        elif not day: undated.append(r)
        elif in_period: selected.append(r)
    sort=f.get('sort','sent_at');direction=f.get('direction','desc')
    if sort not in ('sent_at','event_start','sent','delivered','delivery_rate','open_rate','ctr') or direction not in ('asc','desc'): raise ValueError('Неизвестная сортировка')
    def value(r): return r['rates'].get(sort,{}).get('value') if sort in ('delivery_rate','open_rate','ctr') else r.get(sort)
    for rows in (selected,history,undated):
        rows.sort(key=lambda r:r['key']);known=[r for r in rows if value(r) is not None];missing=[r for r in rows if value(r) is None]
        known.sort(key=value,reverse=direction=='desc');rows[:]=known+missing
    kpi_rows=[r for r in selected if r['test_status']!='test']
    groups=group_campaigns(kpi_rows);summary=measures(kpi_rows)
    historical_metrics=measures([r for r in history if r['test_status']!='test'])
    for name in FORMULAS:
        historical_metrics[name]=None
        historical_metrics['rates'][name]['value']=None
        historical_metrics['rates'][name]['unavailable_reason']='Уникальность счетчиков XLSX не подтверждена'
    summary.update(campaigns=len(groups),launches=len(kpi_rows))
    days={}
    for r in kpi_rows: days.setdefault(date_local(r['sent_at']),[]).append(r)
    activity=[dict(day=d,launches=len(rows),metrics=measures(rows)) for d,rows in sorted(days.items())]
    event_rows=[]
    for e in events:
        linked=[r for r in kpi_rows if e['id'] in r['event_ids']]
        if f.get('event') and e['id']!=f['event']: continue
        if f.get('vendor') and f['vendor'] not in (vendors(e['title']) or [e['vendor']]):continue
        if f.get('country') and f['country'] not in e.get('regions',[]):continue
        if not linked and not e.get('schedule') and f.get('event')!=e['id']: continue
        event_rows.append(dict(id=e['id'],title=e['title'],metrics=measures(linked),launches=len(linked),
                               vendor=e['vendor'],start_date=min(e['dates']) if e['dates'] else None,dates=e['dates'],
                               registration_lists=e['registration_lists'],registration_sources=e['registration_sources'],
                               registration_archive=e.get('registration_archive',False),
                               registration_updated_at=min((s['success_at'] for s in e['sync'] if s.get('success_at')),default=None),
                               registrations=e['registrations'],attended=e['attended'],leads=e.get('outcomes',{}).get('leads'),
                               result_scope='Текущий подтвержденный итог мероприятия; не атрибуция email и не регистрации за выбранные даты'))
    event_rows.sort(key=lambda e:(e['start_date'] or '9999',e['title']))
    known_registrations=[e['registrations'] for e in event_rows if e['registrations'] is not None]
    known_event_ids={e['id'] for e in event_rows if e['registrations'] is not None}
    unique_emails={str(c['email']).strip().casefold() for e in events if e['id'] in known_event_ids for c in e['contacts'] if c.get('email')}
    registration_summary=dict(events=len(event_rows),known=len(known_registrations),total=sum(known_registrations) if known_registrations else None,
                              unique=len(unique_emails) if known_registrations else None,unique_basis='Уникальные email по тем же подключённым мероприятиям, без повторов между событиями')
    timestamps=lambda kind: sorted(r['source_at'] for r in all_rows if r['kind']==kind and r['source_at'])
    source_dates={k:dict(latest=max(timestamps(k),default=None),oldest=min(timestamps(k),default=None)) for k in ('api','scenario')}
    keys={r['key'] for r in selected}
    # Rebuild windows after manual event overrides, using all actual sends for boundaries.
    stages=[]
    for event in events:
        if not f.get('event') or event['id']!=f['event']: continue
        sends={}
        for row in all_rows:
            if row['kind']=='api' and row['test_status']!='test' and event['id'] in row['event_ids'] and row['sent_at'] and row['sent_at']<=now:
                sends.setdefault(row['sent_at'],[]).append(row)
        times=sorted(sends)
        for i,start in enumerate(times):
            end=times[i+1] if i+1<len(times) else now
            contacts=[c for c in event['contacts'] if c.get('registered_at') and start<=c['registered_at']<end]
            for row in sends[start]:
                if row['key'] not in keys: continue
                attributed=[c for c in contacts if c.get('source_evidence') and (c.get('utm_campaign') in (row['id'],row['key']) or c.get('utm_content')==row['key'])]
                stages.append(dict(key=row['key'],title=row['title'],sent_at=start,until=end,simultaneous=len(sends[start]),
                    registrations_in_window=len(contacts) if event['registrations'] is not None else None,
                    attributed_in_window=len(attributed) if event['registrations'] is not None else None))
    return dict(generated_at=now,period=p,filters=f,types=TYPES,test_statuses=TESTS,summary=summary,rows=selected,kpi_scope='real_only',excluded_tests=sum(r['test_status']=='test' for r in selected),
                campaign_groups=groups,history=dict(rows=history,metrics=historical_metrics,
                scenarios=len({r['scenario_id'] for r in history}),blocks=len(history),launches=None),
                undated=undated,events=event_rows,registration_summary=registration_summary,activity=activity,stages=[s for s in stages if s['key'] in keys],
                pending_classification=pending,source_dates=source_dates,conflicts=[dict(key=r['key'],issues=r['issues']) for r in selected+history if r['issues']],
                options=dict(events=[dict(id=e['id'],title=e['title']) for e in events],
                vendors=sorted({v for r in all_rows for v in r['vendors']}|{v for e in events if e.get('schedule') for v in (vendors(e['title']) or ([e['vendor']] if e['vendor']!='Не указан' else []))}),countries=sorted({v for r in all_rows for v in r['countries']})),
                definitions=dict(formulas=FORMULAS,counts='Запуск = отдельный ID API. Кампания = этот же ID либо явно подтвержденная группа ID. Схожесть названия не используется.',
                unique='API: сумма уникальных контактов внутри каждого запуска; один человек в разных запусках учитывается повторно. read_unique Selzy включает также перешедших по ссылке.',
                snapshots='XLSX без времени срабатываний исключены из KPI периода. Уникальность счетчиков статусов XLSX не подтверждена; OR и CTR для них не рассчитываются.',
                metrics='Накопительные показатели API по запускам выбранных дат, актуальные на время получения. Это не события открытий именно в выбранные даты.'))

def classify(store, body):
    if not isinstance(body,dict): raise ValueError('Нужен объект классификации')
    key=body.get('key');changes=body.get('values')
    if not isinstance(changes,dict) or not changes or set(changes)-{'communication_type','test_status','campaign_group','event_ids'}: raise ValueError('Неверные поля классификации')
    rows,events,_=source_rows(store)
    if not isinstance(key,str) or key not in {r['key'] for r in rows}: raise ValueError('ID источника не найден')
    if 'communication_type' in changes and (not isinstance(changes['communication_type'],str) or changes['communication_type'] not in TYPES): raise ValueError('Неизвестный тип')
    if 'test_status' in changes and (not isinstance(changes['test_status'],str) or changes['test_status'] not in TESTS): raise ValueError('Неизвестный статус теста')
    if 'campaign_group' in changes:
        group=changes['campaign_group']
        if group is not None and (not isinstance(group,str) or not re.fullmatch(r'[\w .:-]{1,100}',group) or not key.startswith('api:')): raise ValueError('Группа допустима только для API, до 100 символов')
    if 'event_ids' in changes and (not isinstance(changes['event_ids'],list) or any(not isinstance(v,str) or v not in {e['id'] for e in events} for v in changes['event_ids'])): raise ValueError('Неизвестное мероприятие')
    with store.db() as db:
        old=db.execute('SELECT payload FROM mail_classifications WHERE source_key=?',(key,)).fetchone()
        payload=json.loads(old[0]) if old else {};payload.update(changes)
        db.execute('INSERT OR REPLACE INTO mail_classifications VALUES(?,?,?)',(key,json.dumps(payload,ensure_ascii=False),utcnow()))
    store.ops.audit('mail_classified',key,','.join(sorted(changes)))
    return dict(saved=True)

def export_csv(data):
    buffer=io.StringIO(newline='');w=csv.writer(buffer,delimiter=';')
    def cell(v):
        text='' if v is None else str(v)
        return "'"+text if text.lstrip().startswith(('=','+','-','@')) or text.startswith(('\t','\r')) else text
    def line(values): w.writerow([cell(v) for v in values])
    line(['Период UTC+5',data['period']['start'],data['period']['end']]);line(['Сформирован UTC',data['generated_at']])
    line(['Фильтры',json.dumps(data['filters'],ensure_ascii=False,sort_keys=True)]);line(['API',data['source_dates']['api']['latest'],'XLSX',data['source_dates']['scenario']['latest']])
    line(['Накопительные регистрации · не за период отправок',data['registration_summary']['total'],'Уникальные email',data['registration_summary']['unique'],data['registration_summary']['unique_basis']])
    line(['Раздел','ID источника','Дата отправки UTC+5','Дата начала ивента','Название','Тип','Источник','Мероприятие','Вендор','Тест','Подтвержденная группа','Отправлено','Доставлено','Открытия','Клики','Отписки','Спам','DR %','OR %','CTR %','Полнота / примечания','Регистрации ивента · накопительно','Возвраты доставки (hard + soft)','Bounce Rate %','Отписки %','Жалобы %'])
    for section,rows in [('Период API',data['rows']),('Исторические XLSX',data['history']['rows']),('Без даты API',data['undated'])]:
        for r in rows:
            line([section,r['key'],sent_local(r['sent_at']),r.get('event_start'),r['title'],TYPES[r['communication_type']],r['kind'],', '.join(e['title'] for e in r['events']),', '.join(r['vendors']),TESTS[r['test_status']],r.get('campaign_group'),
                  *[r.get(k) for k in ('sent','delivered','opened','clicked','unsubscribed','spam')],
                  *[r.get('rates',{}).get(k,{}).get('value') for k in ('delivery_rate','open_rate','ctr')],
                  'Неизвестно: '+', '.join(k for k in METRICS if r.get(k) is None)+'; '+('; '.join(r['issues']))+(' Снимок '+str(r['period']) if r['kind']=='scenario' else ''),
                  '; '.join(e['title']+': '+str(e['registrations'] if e['registrations'] is not None else 'Не подключено') for e in r['events']),r.get('bounced'),*[r.get('rates',{}).get(k,{}).get('value') for k in ('bounce_rate','unsubscribe_rate','spam_rate')]])
    line([])
    line(['Регистрации по мероприятиям · текущие итоги, не атрибуция рассылкам'])
    line(['Дата начала ивента','Мероприятие','Вендор','Регистрации','Список Selzy','Запуски API в срезе'])
    for e in data['events']:line([e['start_date'],e['title'],e['vendor'],e['registrations'],','.join(map(str,e['registration_lists'])),e['launches']])
    return ('\ufeff'+buffer.getvalue()).encode('utf8')

def print_report(data):
    from html import escape
    e=lambda v: escape('—' if v is None else str(v))
    s=data['summary']
    def count(k):
        c=s['coverage'][k]
        return e(s[k] if s[k] is not None else c['known_sum'])+' · известно '+str(c['known'])+'/'+str(c['total'])
    rows=''.join('<tr>'+''.join('<td>'+e(v)+'</td>' for v in [sent_local(r['sent_at']),r.get('event_start'),r['title'],r['key'],TYPES[r['communication_type']],TESTS[r['test_status']],', '.join(x['title'] for x in r['events']),r['sent'],r['delivered'],r['opened'],r['clicked'],*[round(r['rates'][k]['value'],2) if r['rates'][k]['value'] is not None else None for k in ('delivery_rate','open_rate','ctr')],r['unsubscribed'],r['spam'],'; '.join(x['title']+': '+str(x['registrations'] if x['registrations'] is not None else '—') for x in r['events']),r.get('bounced'),*[round(r['rates'][k]['value'],2) if r['rates'][k]['value'] is not None else None for k in ('bounce_rate','unsubscribe_rate','spam_rate')]])+'</tr>' for r in data['rows'])
    event_results=''.join('<tr>'+''.join('<td>'+e(v)+'</td>' for v in [x['start_date'],x['title'],x['vendor'],x['registrations'],','.join(map(str,x['registration_lists']))])+'</tr>' for x in data['events'])
    history=''.join('<tr>'+''.join('<td>'+e(v)+'</td>' for v in [r['scenario_name'],r['key'],r['title'],r['period'],r['source_at'],r['sent'],r['delivered']])+'</tr>' for r in data['history']['rows'])
    rates=' · '.join(e(k)+': '+e(round(v['value'],2) if v['value'] is not None else None)+'% ('+str(v['known'])+'/'+str(v['total'])+')' for k,v in s['rates'].items())
    return ('<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="robots" content="noindex,nofollow"><title>ABRIS · Отчет маркетинга</title>'
            '<link rel="stylesheet" href="/static/style.css"><style>@page{size:A4 landscape;margin:10mm}</style><body class="marketing-print"><h1>ABRIS · Сводка рассылок</h1>'
            '<p>Период UTC+5: '+e(data['period']['start'])+' — '+e(data['period']['end'])+' · сформирован UTC: '+e(data['generated_at'])+'</p>'
            '<p>Кампании: '+str(s['campaigns'])+' · запуски: '+str(s['launches'])+' · отправлено: '+count('sent')+' · доставлено: '+count('delivered')+'</p>'
            '<section class="registration-totals"><h2>Накопительные регистрации · вне KPI периода</h2><p>Итоги списков на момент получения, не регистрации за выбранные даты отправок.</p><p>Регистрации мероприятий: '+e(data['registration_summary']['total'])+' · уникальные email: '+e(data['registration_summary']['unique'])+' · данные '+str(data['registration_summary']['known'])+'/'+str(data['registration_summary']['events'])+' событий</p></section>'
            '<p>'+rates+'</p><p>Фильтры: '+e(json.dumps(data['filters'],ensure_ascii=False))+'</p>'
            '<p>API получено: '+e(data['source_dates']['api']['latest'])+' · XLSX получено: '+e(data['source_dates']['scenario']['latest'])+'</p>'
            '<p>Ctrl+P → Сохранить как PDF. Проценты по запускам с обоими известными счетчиками. Покрытие указано в скобках.</p>'
            '<h2>Обычные запуски выбранного периода</h2><table><thead><tr>'+''.join('<th>'+e(v)+'</th>' for v in ['Отправка UTC+5','Дата начала ивента','Название','ID','Тип','Тест','Мероприятие','Отправлено','Доставлено','Открытия','Клики','DR %','OR %','CTR %','Отписки','Спам','Регистрации ивента · накопительно','Возвраты доставки (hard + soft)','Bounce Rate %','Отписки %','Жалобы %'])+'</tr></thead><tbody>'+rows+'</tbody></table>'
            '<h2>Исторические XLSX · исключены из KPI периода</h2><p>Срабатывания без дат. Уникальность счетчиков не подтверждена.</p><table><thead><tr>'+''.join('<th>'+e(v)+'</th>' for v in ['Сценарий','ID','Письмо','Период снимка','Получен UTC','Отправлено','Доставлено'])+'</tr></thead><tbody>'+history+'</tbody></table>'
            '<h2>Регистрации по всем мероприятиям</h2><p>Текущие итоги списков регистрации. Это не атрибуция письмам и не регистрации только за выбранный период отправок.</p><table><thead><tr>'+''.join('<th>'+e(v)+'</th>' for v in ['Дата начала','Мероприятие','Вендор','Регистрации','Списки Selzy'])+'</tr></thead><tbody>'+event_results+'</tbody></table></body></html>').encode('utf8')
