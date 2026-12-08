"""Optional named viewers; no invitations or passwords are sent externally."""
import re,secrets,hashlib
from password_auth import password_hash,password_valid
from integration import utcnow

TEAM_ROLES=frozenset({'commercial','marketing'})

class Accounts:
    def __init__(self,store):
        self.store=store
        with store.db() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS reporting_users(id TEXT PRIMARY KEY,login TEXT NOT NULL UNIQUE,password_hash TEXT NOT NULL,enabled INTEGER NOT NULL DEFAULT 1,created_at TEXT NOT NULL,role TEXT NOT NULL DEFAULT 'viewer');
            CREATE TABLE IF NOT EXISTS user_sessions(token_hash TEXT PRIMARY KEY,user_id TEXT NOT NULL);
            ''')
            db.execute('BEGIN IMMEDIATE')
            if 'role' not in {r['name'] for r in db.execute('PRAGMA table_info(reporting_users)')}:
                db.execute("ALTER TABLE reporting_users ADD COLUMN role TEXT NOT NULL DEFAULT 'viewer'")
    def list(self):
        with self.store.db() as db:return [dict(r) for r in db.execute('SELECT id,login,enabled,created_at,role FROM reporting_users ORDER BY login')]
    def create(self,login,role='viewer'):
        if not isinstance(role,str) or role not in TEAM_ROLES | {'viewer'}:raise ValueError('Неверная роль')
        if not isinstance(login,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9@._+-]{2,100}',login):raise ValueError('Логин: 3–101 латинских символов, цифр, @ . _ + -')
        login=login.lower();uid=secrets.token_urlsafe(18);password=secrets.token_urlsafe(20)
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM reporting_users WHERE login=?',(login,)).fetchone():raise ValueError('Логин уже существует')
            db.execute('INSERT INTO reporting_users(id,login,password_hash,created_at,role) VALUES(?,?,?,?,?)',(uid,login,password_hash(password),utcnow(),role))
        self.store.ops.audit('viewer_created',uid,login);return dict(id=uid,login=login,password=password,role=role)
    def verify(self,login,password):
        if not isinstance(login,str):return None
        with self.store.db() as db:r=db.execute('SELECT id,password_hash FROM reporting_users WHERE login=? AND enabled=1',(login.strip().lower(),)).fetchone()
        return r['id'] if r and password_valid(password,r['password_hash']) else None
    def disable(self,uid):
        with self.store.db() as db:
            if not db.execute('SELECT 1 FROM reporting_users WHERE id=?',(uid,)).fetchone():raise ValueError('Пользователь не найден')
            db.execute('UPDATE reporting_users SET enabled=0 WHERE id=?',(uid,));db.execute('DELETE FROM sessions WHERE token_hash IN (SELECT token_hash FROM user_sessions WHERE user_id=?)',(uid,));db.execute('DELETE FROM user_sessions WHERE user_id=?',(uid,))
        self.store.ops.audit('viewer_disabled',uid)
    def attach(self,cookie,uid):
        token=cookie[1].split('=',1)[1].split(';',1)[0]
        key=hashlib.sha256(token.encode()).hexdigest()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('SELECT 1 FROM reporting_users WHERE id=? AND enabled=1',(uid,)).fetchone():
                db.execute('DELETE FROM sessions WHERE token_hash=?',(key,))
                return False
            db.execute('INSERT INTO user_sessions VALUES(?,?)',(key,uid))
            return True
