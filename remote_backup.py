"""Private S3 backup with read-back verification; credentials never leave server."""
import os,hashlib
from urllib.parse import urlparse

def upload(path,digest,previous=None,client=None):
    names=('ENDPOINT','BUCKET','REGION','ACCESS_KEY_ID','SECRET_ACCESS_KEY')
    cfg={k:os.environ.get('BACKUP_S3_'+k,'') for k in names}
    if not all(cfg.values()):return dict(configured=False,error='Внешнее хранилище не настроено')
    key='reporting/'+path.name
    if previous and previous.get('verified') and previous.get('sha256')==digest and previous.get('key')==key:return previous
    try:
        if urlparse(cfg['ENDPOINT']).scheme!='https':raise ValueError('HTTPS required')
        if client is None:
            import boto3
            from botocore.config import Config
            client=boto3.client('s3',endpoint_url=cfg['ENDPOINT'],region_name=cfg['REGION'],aws_access_key_id=cfg['ACCESS_KEY_ID'],aws_secret_access_key=cfg['SECRET_ACCESS_KEY'],config=Config(connect_timeout=10,read_timeout=30,retries={'max_attempts':2},s3={'addressing_style':os.environ.get('BACKUP_S3_ADDRESSING_STYLE','virtual')}))
        with path.open('rb') as body:client.put_object(Bucket=cfg['BUCKET'],Key=key,Body=body,ContentType='application/vnd.sqlite3',Metadata={'sha256':digest})
        response=client.get_object(Bucket=cfg['BUCKET'],Key=key);body=response['Body'];check=hashlib.sha256()
        try:
            while True:
                part=body.read(1024*1024)
                if not part:break
                check.update(part)
        finally:body.close()
        if check.hexdigest()!=digest:raise ValueError('Read-back checksum differs')
        return dict(configured=True,verified=True,key=key,sha256=digest,error=None)
    except Exception:return dict(configured=True,verified=False,error='Не удалось выгрузить и проверить внешнюю копию')
