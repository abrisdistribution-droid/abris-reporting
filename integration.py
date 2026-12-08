"""Read-only, rate-limited Selzy adapter. Never logs request bodies or signed URLs."""
import csv, io, json, time, threading, re, urllib.request, urllib.parse, urllib.error
from datetime import datetime, timezone

class IntegrationError(Exception):
    pass

class Selzy:
    def __init__(self,key,interval=1.15):
        if not key: raise IntegrationError('Не задан серверный SELZY_API_KEY')
        self.key=key;self.interval=interval;self.lock=threading.Lock();self.last=0

    def call(self,method,**params):
        allowed={'getLists','getFields','getCampaigns','getCampaignCommonStats','listMessages','async/exportContacts','async/getTaskResult','async/getCampaignDeliveryStats','listHooks'}
        if method not in allowed: raise IntegrationError('Метод не разрешен адаптером только для чтения')
        body=urllib.parse.urlencode(dict(api_key=self.key,format='json',**params),doseq=True).encode()
        for attempt in range(4):
            with self.lock:
                time.sleep(max(0,self.last+self.interval-time.monotonic()))
                self.last=time.monotonic()
            try:
                req=urllib.request.Request('https://api.selzy.com/en/api/'+method,data=body,headers={'User-Agent':'ABRIS-Reporting/1.0','Content-Type':'application/x-www-form-urlencoded'})
                with urllib.request.urlopen(req,timeout=35) as res:
                    raw=res.read(25_000_001)
                if len(raw)>25_000_000:raise IntegrationError('Ответ Selzy превышает допустимый размер')
                response=json.loads(raw)
            except (urllib.error.URLError,TimeoutError,json.JSONDecodeError,OSError):
                if attempt==3:raise IntegrationError('Сетевая ошибка Selzy; предыдущие данные сохранены')
                time.sleep(2**attempt*2);continue
            if 'error' in response:
                code=str(response.get('code','api_error'))
                if 'limit' in code.lower() and attempt<3:
                    time.sleep(65);continue
                raise IntegrationError('Selzy: '+code[:80])
            if 'result' not in response:raise IntegrationError('Selzy не вернул result')
            return response['result']
        raise IntegrationError('Selzy: исчерпаны повторы')

    def campaigns(self):
        out=[];offset=0
        while True:
            rows=self.call('getCampaigns',limit=10000,offset=offset)
            if not isinstance(rows,list):raise IntegrationError('Неверный формат списка кампаний')
            out.extend(rows)
            if len(rows)<10000:return out
            offset+=len(rows)
            if offset>1_000_000:raise IntegrationError('Превышен предел пагинации кампаний')

    def contacts(self,list_id,identity_only=False):
        params={'list_id':list_id}
        if identity_only:params['field_names[]']=['id','email','email_status','email_list_ids','email_subscribe_times']
        return self.email_members(self.report_rows(self.call('async/exportContacts',**params)),list_id)

    @staticmethod
    def email_members(rows,list_id):
        # Selzy also exports contacts whose phone alone belongs to this list.
        # Only explicit email membership is a registration in the email report.
        if any('email_list_ids' not in r for r in rows):raise IntegrationError('В экспорте нет принадлежности email к списку; прежние данные сохранены')
        return [r for r in rows if str(r.get('email') or '').strip() and str(list_id) in {x.strip() for x in re.split('[,;]',str(r.get('email_list_ids') or ''))}]

    def database_snapshot(self):
        fields=['email','email_status','contact_status','email_availability','email_last_read_at','email_last_clicked_at']
        return self.report_rows(self.call('async/exportContacts',**{'field_names[]':fields}))

    def report_rows(self,task):
        task_id=task.get('task_uuid')
        if not task_id:raise IntegrationError('Не получен ID экспорта контактов')
        result=task
        for _ in range(45):
            if result.get('status')=='completed' and result.get('file_to_download'):
                try:return self.download_contacts(result['file_to_download'])
                except (urllib.error.URLError,TimeoutError,OSError,csv.Error):raise IntegrationError('Не удалось скачать отчет Selzy; прежние данные сохранены')
            if result.get('status') in ('error','failed','canceled'):raise IntegrationError('Ошибка подготовки экспорта контактов')
            time.sleep(2)
            result=self.call('async/getTaskResult',task_uuid=task_id)
        raise IntegrationError('Экспорт Selzy не завершился за отведенное время')

    def delivery(self,campaign_id):
        rows=self.report_rows(self.call('async/getCampaignDeliveryStats',campaign_id=campaign_id))
        latest={}
        for row in rows:
            email=str(row.get('email') or '').strip().casefold()
            status=str(row.get('send_result') or row.get('status') or '').strip()
            if not email or not status:raise IntegrationError('Неполный отчет статусов доставки')
            if email not in latest or str(row.get('last_update') or '')>=str(latest[email].get('last_update') or ''):latest[email]=row
        counts={}
        for row in latest.values():
            status=str(row.get('send_result') or row.get('status'));counts[status]=counts.get(status,0)+1
        return {'status_counts':counts,'recipients':len(latest),'duplicate_rows':len(rows)-len(latest)}

    @staticmethod
    def download_contacts(url):
        # Download only the vendor-generated signed export; reject local/non-HTTPS targets.
        parsed=urllib.parse.urlsplit(url)
        if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password:
            raise IntegrationError('Небезопасный URL экспорта')
        host=parsed.hostname.lower()
        allowed=host=='userdata.s3.ecomz.net' or host=='selzy.com' or host.endswith('.selzy.com') or host.endswith('.amazonaws.com') or host.endswith('.amazonaws.com.cn')
        if not allowed:raise IntegrationError('Не подтвержден домен выгрузки Selzy')
        req=urllib.request.Request(url,headers={'User-Agent':'ABRIS-Reporting/1.0'})
        with urllib.request.urlopen(req,timeout=60) as response:
            final=urllib.parse.urlsplit(response.geturl())
            if final.scheme!='https' or final.hostname!=parsed.hostname:raise IntegrationError('Неожиданное перенаправление выгрузки')
            raw=response.read(40_000_001)
        if len(raw)>40_000_000:raise IntegrationError('Слишком большой файл контактов')
        try:text=raw.decode('utf-8-sig')
        except UnicodeDecodeError:raise IntegrationError('Не поддержана кодировка экспорта')
        if not text.strip():raise IntegrationError('Пустой файл без заголовков; прежний список сохранен')
        try:dialect=csv.Sniffer().sniff(text[:10000],delimiters=',;\t')
        except csv.Error:dialect=csv.excel
        reader=csv.DictReader(io.StringIO(text),dialect=dialect)
        if not reader.fieldnames or 'email' not in reader.fieldnames:raise IntegrationError('В экспорте отсутствует колонка email')
        rows=list(reader)
        if any(None in r for r in rows):raise IntegrationError('Поврежденная CSV-строка; список не заменен')
        return rows

def utcnow():return datetime.now(timezone.utc).isoformat(timespec='seconds')
