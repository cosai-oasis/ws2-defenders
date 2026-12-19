"""Operator-issued invitations; no password or OpenWebUI account dependency."""
import argparse
import hashlib
import json
import secrets
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path


def digest(token):
    if not isinstance(token, str) or not 40 <= len(token) <= 128:
        raise ValueError('Invitation or session is invalid or expired.')
    return hashlib.sha256(token.encode()).hexdigest()


class Members:
    def __init__(self, path, *, migrate=False):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS members(id TEXT PRIMARY KEY, name TEXT NOT NULL, roles TEXT NOT NULL, active INTEGER NOT NULL, epoch INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS invitations(hash TEXT PRIMARY KEY, member TEXT NOT NULL, expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions(hash TEXT PRIMARY KEY, member TEXT NOT NULL, expires REAL NOT NULL);
            ''')
            db.execute('BEGIN IMMEDIATE')
            if 'epoch' not in {row[1] for row in db.execute('PRAGMA table_info(members)')}:
                if not migrate:
                    raise ValueError('Legacy member database: drain and back up the service, then explicitly run cloud_members.py --database PATH migrate.')
                db.execute('ALTER TABLE members ADD COLUMN epoch INTEGER NOT NULL DEFAULT 0')

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def issue(self, member, name, roles):
        if not isinstance(member, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', member):
            raise ValueError('Use a stable member ID containing letters, digits, dashes or underscores.')
        if not isinstance(name, str) or not 1 <= len(name) <= 120 or not roles or not set(roles) <= {'red', 'blue', 'harness'}:
            raise ValueError('Provide a name and assigned red, blue or harness roles.')
        token = secrets.token_urlsafe(32)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('SELECT name,roles FROM members WHERE id=?', (member,)).fetchone()
            if existing and (existing[0] != name or set(json.loads(existing[1])) != set(roles)):
                raise ValueError('Existing identity differs. Revoke and explicitly reconcile before changing roles.')
            db.execute('INSERT INTO members(id,name,roles,active) VALUES (?,?,?,1) ON CONFLICT(id) DO UPDATE SET active=1', (member, name, json.dumps(sorted(set(roles)))))
            db.execute('DELETE FROM invitations WHERE member=?', (member,))
            db.execute('INSERT INTO invitations VALUES (?,?,?)', (digest(token), member, time.time()+86400))
        return token

    def preview(self, token):
        with self.db() as db:
            row = db.execute('SELECT m.id,m.name,m.roles FROM invitations i JOIN members m ON m.id=i.member WHERE i.hash=? AND i.expires>? AND m.active=1', (digest(token), time.time())).fetchone()
        if not row:
            raise ValueError('Invitation or session is invalid or expired.')
        return {'id': row[0], 'name': row[1], 'teams': json.loads(row[2])}

    def redeem(self, token):
        fresh = secrets.token_urlsafe(32)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT m.id FROM invitations i JOIN members m ON m.id=i.member WHERE i.hash=? AND i.expires>? AND m.active=1', (digest(token), time.time())).fetchone()
            if not row:
                raise ValueError('Invitation or session is invalid or expired.')
            changed = db.execute('DELETE FROM invitations WHERE hash=?', (digest(token),)).rowcount
            if changed != 1:
                raise ValueError('Invitation already used.')
            db.execute('DELETE FROM sessions WHERE member=?', (row[0],))
            db.execute('INSERT INTO sessions VALUES (?,?,?)', (digest(fresh), row[0], time.time()+7*86400))
        return fresh

    def authenticate(self, token):
        return self.authenticate_context(token)[0]

    def authenticate_context(self, token):
        with self.db() as db:
            row = db.execute('SELECT m.id,m.epoch FROM sessions s JOIN members m ON m.id=s.member WHERE s.hash=? AND s.expires>? AND m.active=1', (digest(token), time.time())).fetchone()
        if not row:
            raise ValueError('Open your personal invitation to activate this workspace.')
        return row

    def roster(self):
        with self.db() as db:
            return {row[0]: json.loads(row[1]) for row in db.execute('SELECT id,roles FROM members WHERE active=1')}

    def revoke(self, member):
        with self.db() as db:
            db.execute('UPDATE members SET active=0,epoch=epoch+1 WHERE id=?', (member,))
            db.execute('DELETE FROM sessions WHERE member=?', (member,))
            db.execute('DELETE FROM invitations WHERE member=?', (member,))

    def epochs(self):
        with self.db() as db:
            return dict(db.execute('SELECT id,epoch FROM members WHERE active=1'))

    def signout(self, token):
        with self.db() as db:
            db.execute('DELETE FROM sessions WHERE hash=?', (digest(token),))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--database', required=True)
    sub = p.add_subparsers(dest='action', required=True)
    invite = sub.add_parser('invite')
    invite.add_argument('--member', required=True)
    invite.add_argument('--name', required=True)
    invite.add_argument('--roles', nargs='+', required=True, choices=['red', 'blue', 'harness'])
    invite.add_argument('--origin', required=True)
    revoke = sub.add_parser('revoke')
    revoke.add_argument('--member', required=True)
    sub.add_parser('migrate', help='Explicit legacy schema upgrade; first drain/back up and update service and CLI together.')
    args = p.parse_args()
    members = Members(args.database, migrate=args.action == 'migrate')
    if args.action == 'invite':
        from urllib.parse import urlsplit
        origin = urlsplit(args.origin)
        if origin.scheme != 'https' or not origin.netloc or origin.path not in ('', '/') or origin.query or origin.fragment:
            p.error('Use an HTTPS origin.')
        print(args.origin.rstrip('/') + '/join#' + members.issue(args.member, args.name, args.roles))
    elif args.action == 'revoke':
        members.revoke(args.member)
    else:
        print('Member schema ready. Use only the matching service and operator CLI.')


if __name__ == '__main__':
    main()
