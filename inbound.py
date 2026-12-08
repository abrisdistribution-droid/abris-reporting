"""Authenticated registration-attribution ingress for a future landing/CRM integration."""
import hashlib,hmac,secrets,json,re
from integration import utcnow

def issue_token(store):
    token=secrets.token_urlsafe(36)
    with store.db() as db:db.execute("INSERT OR REPLACE INTO meta VALUES('attribution_ingress_hash',?)",(hashlib.sha256(token.encode()).hexdigest(),))
    store.ops.audit('attribution_api_token_rotated');return token

def receive(store,environ):
    # A secret for server-to-server use only; never embed it in public landing JavaScript.
    auth=environ.get('HTTP_AUTHORIZATION','')
    if not auth.startswith('Bearer ') or len(auth)>200:raise PermissionError('Нужен ключ интеграции')
    with store.db() as db:r=db.execute("SELECT value FROM meta WHERE key='attribution_ingress_hash'").fetchone()
    if not r or not hmac.compare_digest(hashlib.sha256(auth[7:].encode()).hexdigest(),r[0]):raise PermissionError('Неверный ключ интеграции')
    try:n=int(environ.get('CONTENT_LENGTH') or 0)
    except ValueError:raise ValueError('Неверная длина запроса')
    if not 0<n<=200000 or 'application/json' not in environ.get('CONTENT_TYPE',''):raise ValueError('Ожидается JSON не более 200 КБ')
    data=json.loads(environ['wsgi.input'].read(n))
    if not isinstance(data,dict) or not isinstance(data.get('rows'),list) or len(data['rows'])>500:raise ValueError('Ожидаются event и не более 500 rows')
    count=store.ops.import_attribution(data.get('event'),data['rows'])
    store.ops.audit('attribution_api_import',data.get('event'),'rows='+str(count))
    return {'saved':count,'at':utcnow()}
