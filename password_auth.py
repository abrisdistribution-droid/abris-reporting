"""Password hashing and a script-free login page. No plaintext password persistence."""
import hashlib,hmac,secrets,html

def password_hash(password):
    salt=secrets.token_hex(16)
    digest=hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1).hex()
    return 'scrypt$'+salt+'$'+digest

def password_valid(password,encoded):
    if not isinstance(password,str) or len(password)>256:return False
    try:
        algorithm,salt,digest=encoded.split('$')
        if algorithm!='scrypt' or len(salt)!=32 or len(digest)!=128:return False
        actual=hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1).hex()
        return hmac.compare_digest(actual,digest)
    except (ValueError,TypeError):return False

def login_html(nonce,owner_token='',error='',*,owner_only=False):
    esc=html.escape
    username_field = '<label for="username">Логин</label><input id="username" name="username" autocomplete="username" maxlength="101" placeholder="Для пароля владельца оставьте пустым">'
    prompt = 'Для доступа команды введите персональный логин и пароль.'
    return f'''<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow"><title>ABRIS · Вход в отчетность</title><style>
    *{{box-sizing:border-box}}body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#edf3f7;color:#193f59;font:15px Arial,sans-serif;padding:24px}}main{{background:white;border:1px solid #d8e4ed;border-radius:8px;padding:36px;width:100%;max-width:430px;box-shadow:0 10px 40px #173f5910}}img{{width:100px;height:auto}}h1{{font-size:24px;margin:24px 0 12px}}p{{line-height:1.6;color:#62798b}}label{{display:block;font-weight:bold;margin:24px 0 10px}}input{{width:100%;padding:13px;border:1px solid #b5cbdc;border-radius:4px;font-size:17px}}button{{margin-top:18px;background:#217bb7;color:white;border:0;border-radius:4px;padding:14px;width:100%;font-size:15px;cursor:pointer}}.error{{color:#ad2828;background:#fff0f0;padding:10px;border-radius:4px}}small{{display:block;color:#718798;margin-top:24px;line-height:1.6}}
    </style></head><body><main><img src="/static/logo.png" alt="ABRIS"><h1>Вход в отчетность</h1><p>{prompt}</p>{'<p class="error" role="alert">'+esc(error)+'</p>' if error else ''}<form method="post" action="/login"><input type="hidden" name="csrf" value="{esc(nonce)}"><input type="hidden" name="owner_token" value="{esc(owner_token)}">{username_field}<label for="password">Пароль</label><input id="password" name="password" type="password" autocomplete="current-password" maxlength="256" required><button type="submit">Войти</button></form><small>ABRIS Distribution · Доступ к данным ограничен паролем.</small></main></body></html>'''.encode()
