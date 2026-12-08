"""Mail inventory and temporal registration windows with explicit evidence boundaries."""
import json
from datetime import datetime,timezone
from integration import utcnow

METRICS=('sent','delivered','opened','clicked','unsubscribed','spam','errors','bounced')
def group_campaigns(rows):
    """Only stable IDs or an explicit owner-confirmed group; never fuzzy titles."""
    groups={}
    for row in rows:
        key=row.get('campaign_group') or row['key']
        groups.setdefault(key,[]).append(row)
    return [dict(title=members[0].get('group_title') or members[0]['title'],key=key,members=members,metrics=totals(members)) for key,members in groups.items()]

def totals(rows):
    out={'count':len(rows),'coverage':{}}
    for key in METRICS:
        known=[r[key] for r in rows if type(r.get(key)) is int]
        out[key]=sum(known) if len(known)==len(rows) and rows else None
        out['coverage'][key]=dict(known=len(known),total=len(rows),known_sum=sum(known) if known else None)
    for label,a,b in [('delivery_rate','delivered','sent'),('open_rate','opened','delivered'),('ctr','clicked','delivered'),('ctor','clicked','opened')]:
        out[label]=out[a]/out[b]*100 if out[a] is not None and out[b] else None
    return out

def report(store,filters=None,events=None,compute_windows=True):
    from model import excluded_test_campaign,date_utc,date_local
    f=filters or {};events=events if events is not None else store.report(with_contacts=True,include_tests=bool(f.get('include_tests')))['events'];rows={};now=utcnow()
    from mail_classification import context
    with store.db() as db:
        test_ctx=context(db)
        for r in db.execute('SELECT * FROM campaigns'):
            c=json.loads(r['metadata']);s=json.loads(r['stats']) if r['stats'] else {}
            if excluded_test_campaign(c,test_ctx,'api:'+str(r['id'])) and not f.get('include_tests'):continue
            # Drafts are not launches. A sent counter or an explicit sending status is evidence.
            if not (s.get('sent',0)>0 or c.get('status') in ('completed','analysed','started','in_progress','sending')):continue
            key='api:'+str(r['id']);delivery=store.delivery_fields(db,r['id'],s.get('sent'))
            audience_matches=[e['id'] for e in events if str(c.get('list_id')) in {str(x) for x in e['invitation_lists']}]
            rows[key]=dict(key=key,id=str(r['id']),kind='api',title=c.get('subject') or 'Без темы',event_ids=audience_matches if len(audience_matches)==1 else [],binding='exact_invitation_list' if len(audience_matches)==1 else None,sent_at=date_utc(c.get('start_time')),source_at=r['stats_at'],period=None,role='unclassified',sent=s.get('sent'),delivered=s.get('delivered'),opened=s.get('read_unique'),clicked=s.get('clicked_unique'),unsubscribed=s.get('unsubscribed'),spam=s.get('spam'),errors=delivery.get('errors'),bounce=delivery.get('bounce'),bounced=delivery.get('bounced'),delivery_source_at=delivery.get('delivery_source_at'))
        for r in db.execute('SELECT * FROM scenarios'):
            p=json.loads(r['payload'])
            for b in p.get('blocks',[]):
                if b.get('type')!='email.message':continue
                key='scenario:'+r['id']+':'+b['id'];s=b.get('statuses',{})
                if not f.get('include_tests') and excluded_test_campaign({},test_ctx,key,title=b.get('details') or b.get('name',''),scenario=p.get('name','')):continue
                rows[key]=dict(key=key,id=b['id'],scenario_id=r['id'],scenario_name=p.get('name'),kind='scenario',title=b.get('details') or b.get('name'),event_ids=[],sent_at=None,source_at=r['source_at'],period=p.get('_period'),role='unclassified',sent=s.get('ok_sent'),delivered=s.get('ok_delivered'),opened=s.get('ok_read'),clicked=s.get('ok_link_visited'),errors=s.get('error'),unsubscribed=None,spam=None)
    for e in events:
        for m in e['messages']:
            key='api:'+m['id'] if m['source']=='campaign_api' else 'scenario:'+m['scenario_id']+':'+m['id']
            if key in rows:
                if e['id'] not in rows[key]['event_ids']:rows[key]['event_ids'].append(e['id'])
                if m.get('role')!='unclassified':rows[key]['role']=m['role']
    selected=[]
    for r in rows.values():
        if f.get('event') and f['event'] not in r['event_ids']:continue
        if f.get('kind') in ('api','scenario') and r['kind']!=f['kind']:continue
        if r['kind']=='api' and (f.get('from') or f.get('to')):
            # A snapshot retrieval date is not a send date.
            day=date_local(r['sent_at']) if r['sent_at'] else None
            if not day or f.get('from') and day<f['from'] or f.get('to') and day>f['to']:continue
        selected.append(r)
    selected.sort(key=lambda r:(r['sent_at'] or '',r['key']),reverse=True)
    stages=[]
    for e in events if compute_windows else []:
        if f.get('event') and e['id']!=f['event']:continue
        mail=sorted([r for r in rows.values() if e['id'] in r['event_ids'] and r['kind']=='api' and r['sent_at'] and r['sent_at']<=now],key=lambda r:(r['sent_at'],r['key']))
        groups={}
        for r in mail:groups.setdefault(r['sent_at'],[]).append(r)
        times=sorted(groups)
        for i,start in enumerate(times):
            end=times[i+1] if i+1<len(times) else now
            window=[c for c in e['contacts'] if c.get('registered_at') and start<=c['registered_at']<end]
            for r in groups[start]:
                if r not in selected:continue
                attributed=[c for c in window if c.get('source_evidence') and (c.get('utm_campaign') in (r['id'],r['key']) or c.get('utm_content')==r['key'])]
                stages.append(dict(event_id=e['id'],event=e['title'],key=r['key'],step=i+1,title=r['title'],sent_at=start,until=end,simultaneous=len(groups[start]),sent=r['sent'],delivered=r['delivered'],opened=r['opened'],clicked=r['clicked'],registrations_in_window=len(window) if e['registrations'] is not None else None,attributed_in_window=len(attributed) if e['registrations'] is not None else None,attribution_complete=False,unknown_registration_dates=e['unknown_registration_dates'],eligible_unregistered=None))
    event_rows=[dict(id=e['id'],title=e['title'],vendor=e['vendor'],registrations=e['registrations'],campaigns=len(group_campaigns([r for r in selected if e['id'] in r['event_ids'] and r['kind']=='api'])),trigger_blocks=sum(e['id'] in r['event_ids'] and r['kind']=='scenario' for r in selected),scenarios=len({r['scenario_id'] for r in selected if r['kind']=='scenario' and e['id'] in r['event_ids']})) for e in events if not f.get('event') or f['event']==e['id']]
    ordinary_rows=[r for r in selected if r['kind']=='api'];campaign_groups=group_campaigns(ordinary_rows)
    ordinary=totals(ordinary_rows);ordinary['launch_count']=ordinary['count'];ordinary['count']=len(campaign_groups)
    return dict(generated_at=now,rows=selected,mail_groups=group_campaigns(selected),campaign_groups=campaign_groups,summary=totals(ordinary_rows),ordinary=ordinary,triggered=totals([r for r in selected if r['kind']=='scenario']),scenario_count=len({r['scenario_id'] for r in selected if r['kind']=='scenario'}),events=event_rows,stages=stages,unlinked=sum(not r['event_ids'] for r in selected),definitions=dict(counts='Кампания и запуск определяются ID API. Общая группа допускается только после подтверждения владельцем; email-блоки сценариев считаются отдельно.',opens='Сумма уникальных открытий внутри каждого письма; один человек в разных письмах учитывается повторно.',windows='Регистрации от времени отправки включительно до следующей отправки исключительно. Совпадение по времени не доказывает источник. Одновременные отправки имеют общее окно; строки окон не суммируются.',missing='Неизвестные счётчики не заменяются нулём. Даты фильтруют обычные отправки API; сценарии XLSX показаны за полный период снимка, поскольку даты отдельных отправок отсутствуют.'))
