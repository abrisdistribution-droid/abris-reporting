"""Explicit event-name aliases; no fuzzy grouping of campaigns or vendor-only matching."""
import re,unicodedata
from datetime import date,timedelta

ALIASES={
 'hpe-checkpoint-dushanbe':['hpe check point day','hpe check point smart choice'],
 'fortinet-fasttrack-2026-10':['fortinet fast track'],
 'lenovo-training-2026-10':['lenovo isg','lenovo online training isg'],
 'selzy-list-267':['hpe morpheus'],
 'hp-cisco-partner-day':['hp cisco partner day'],
 'ccna-powerup':['ccna powerup'],
 'selzy-list-277':['check point ташкент','check point ташкенте','check point кластеризация'],
 'cisco-partner-meetup':['cisco partner meetup','cisco partners meetup'],
 'selzy-list-278':['fortinet security connect'],
 'owner-ibm-fusion-frenzy-2026-11':['ibm fusion frenzy'],
 'hpe-technology-roundtable-2026-11':['hpe technology roundtable'],
 'selzy-list-283':['hpe ai beyond'],
 'owner-abris-tech-day-2026-11':['abris tech day'],
 'selzy-list-300':['fortinet ot business breakfast'],
 'selzy-landing-68424':['lenovo business breakfast'],
 'selzy-list-306':['инфраструктура нового поколения','новых инфраструктурных решениях'],
 'selzy-list-308':['cisco technology workshop'],
 'selzy-list-311':['axis technology solutions workshop'],
 'selzy-list-318':['lenovo day','lenovo day in bishkek'],
 'selzy-list-316':['fortidlp'],
 'selzy-list-313':['fortinet roundtable'],
 'selzy-list-320':['cisco security'],
 'selzy-list-298':['cisco gala night'],
 'selzy-list-325':['huawei tech club','beyond the network'],
 'selzy-list-324':['fortinet beyond the firewall'],
 'selzy-list-322':['check point r82'],
 'selzy-list-288':['lenovo idg','lenovo online training idg'],
}

def normalized(value):
    text=unicodedata.normalize('NFKC',str(value or '')).casefold().replace('сheck','check').replace('сisco','cisco')
    text=re.sub(r'\band\b|&',' ',text)
    return ' '.join(re.sub(r'[^\w]+|_',' ',text).split())

def vendors(title):
    text=normalized(title)
    patterns=[('HPE',r'\bhpe\b|\baruba\b|\bmorpheus\b'),('HP',r'\bhp\b'),
              ('Cisco',r'\bcisco\b|\bccna\b'),('Check Point',r'\bcheck\s*point\b'),
              ('Fortinet',r'\bforti\w*'),('Lenovo',r'\blenovo\b'),('IBM',r'\bibm\b'),
              ('Huawei',r'\bhuawei\b'),('Axis',r'\baxis\b'),('xFusion',r'\bxfusion\b')]
    return [name for name,pattern in patterns if re.search(pattern,text)]

def event_vendor(event):
    found=vendors(event['title'])
    return ' / '.join(found) if found else (event.get('vendor') if event.get('vendor') not in ('ABRIS',None,'') else 'Не указан')

def match_event(title,events,sent_day=None):
    text=' '+normalized(title)+' ';matches=[]
    for e in events:
        names=ALIASES.get(e['id'],[])+[e['title']]
        if not any(len(normalized(name))>=7 and ' '+normalized(name)+' ' in text for name in names):continue
        dates=e.get('dates') or []
        if sent_day and dates:
            day=date.fromisoformat(sent_day)
            if not date.fromisoformat(min(dates))-timedelta(days=60)<=day<=date.fromisoformat(max(dates))+timedelta(days=30):continue
        matches.append(e['id'])
    return matches[0] if len(matches)==1 else None
