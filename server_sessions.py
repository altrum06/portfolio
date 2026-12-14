"""Серверные Flask-сессии с непрозрачным идентификатором в cookie."""
import hashlib
import re
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from flask.json.tag import TaggedJSONSerializer
from flask.sessions import SessionInterface, SessionMixin
from werkzeug.datastructures import CallbackDict


class ServerSession(CallbackDict, SessionMixin):
    def __init__(self, values=None, identifier=None):
        def changed(session):
            session.modified = True
        super().__init__(values, changed)
        self.identifier = identifier
        self.rotate = False
        self.modified = False


class SQLiteSessions(SessionInterface):
    serializer = TaggedJSONSerializer()

    def connect(self, app):
        directory = Path(app.instance_path)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        filename = directory / 'web-sessions.sqlite3'
        filename.touch(mode=0o600, exist_ok=True)
        db = sqlite3.connect(filename, timeout=5)
        db.execute('CREATE TABLE IF NOT EXISTS sessions (key TEXT PRIMARY KEY, expires REAL, value TEXT)')
        return db

    @staticmethod
    def digest(identifier):
        return hashlib.sha256(identifier.encode()).hexdigest()

    def open_session(self, app, request):
        identifier = request.cookies.get(self.get_cookie_name(app), '')
        if not re.fullmatch(r'[A-Za-z0-9_-]{43}', identifier):
            return ServerSession()
        with closing(self.connect(app)) as db:
            row = db.execute('SELECT value FROM sessions WHERE key=? AND expires>?',
                             (self.digest(identifier), time.time())).fetchone()
        return ServerSession(self.serializer.loads(row[0]), identifier) if row else ServerSession()

    def save_session(self, app, session, response):
        name = self.get_cookie_name(app)
        options = {
            'domain': self.get_cookie_domain(app),
            'path': self.get_cookie_path(app),
            'secure': self.get_cookie_secure(app),
            'httponly': self.get_cookie_httponly(app),
            'samesite': self.get_cookie_samesite(app),
        }
        if not session.modified and not session.rotate:
            return
        response.vary.add('Cookie')
        with closing(self.connect(app)) as db, db:
            db.execute('DELETE FROM sessions WHERE expires<=?', (time.time(),))
            if session.identifier and (session.rotate or not session):
                db.execute('DELETE FROM sessions WHERE key=?', (self.digest(session.identifier),))
            if session:
                ttl = app.permanent_session_lifetime.total_seconds()
                expires = time.time() + ttl
                value = self.serializer.dumps(dict(session))
                if session.rotate or not session.identifier:
                    session.identifier = secrets.token_urlsafe(32)
                    db.execute('INSERT INTO sessions VALUES (?, ?, ?)',
                               (self.digest(session.identifier), expires, value))
                else:
                    db.execute('UPDATE sessions SET expires=?, value=? WHERE key=?',
                               (expires, value, self.digest(session.identifier)))
        if session:
            response.set_cookie(name, session.identifier, expires=self.get_expiration_time(app, session), **options)
        else:
            response.delete_cookie(name, **options)
