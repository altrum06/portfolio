"""Портфолио и лаборатория MAGIC с авторизацией через Яндекс ID."""

import base64
import hashlib
import os
import re
import secrets
import time
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import requests
from dotenv import load_dotenv
from flask import Flask, abort, flash, redirect, render_template, request, session, url_for

from server_sessions import SQLiteSessions
from behind_web import THEMES, register_workshop

ROOT = Path(__file__).resolve().parent


def create_app(test_config=None):
    load_dotenv(ROOT / '.env')
    app = Flask(__name__, instance_path=str(ROOT / 'instance'))
    app.session_interface = SQLiteSessions()
    production = os.getenv('APP_ENV') == 'production'
    app.config.from_mapping(
        SECRET_KEY=os.getenv('SECRET_KEY') or None,
        PUBLIC_BASE_URL=os.getenv('PUBLIC_BASE_URL', 'http://127.0.0.1:5000').rstrip('/'),
        YANDEX_CLIENT_ID=os.getenv('YANDEX_CLIENT_ID', ''),
        YANDEX_CLIENT_SECRET=os.getenv('YANDEX_CLIENT_SECRET', ''),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax',
        SESSION_COOKIE_SECURE=production,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        MAGIC_PAIR_BASE_URL=os.getenv('MAGIC_PAIR_BASE_URL', '').rstrip('/'),
        MAX_CONTENT_LENGTH=16 * 1024,
    )
    if test_config:
        app.config.update(test_config)
    if production and (not app.config['SECRET_KEY'] or len(app.config['SECRET_KEY']) < 32):
        raise RuntimeError('Для публикации задайте SECRET_KEY длиной от 32 символов.')
    if not app.config['SECRET_KEY']:
        key_path = Path(app.instance_path) / 'session.key'
        key_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            with open(key_path, 'x', opener=lambda path, flags: os.open(path, flags, 0o600)) as file:
                file.write(secrets.token_hex(32))
        except FileExistsError:
            pass
        app.config['SECRET_KEY'] = key_path.read_text().strip()
    base = urlsplit(app.config['PUBLIC_BASE_URL'])
    if base.scheme not in {'http', 'https'} or not base.netloc or base.query or base.fragment or base.path:
        raise RuntimeError('PUBLIC_BASE_URL должен быть адресом без пути, например http://127.0.0.1:5000')
    if production and base.scheme != 'https':
        raise RuntimeError('Для публикации PUBLIC_BASE_URL должен начинаться с https://')
    if app.config['MAGIC_PAIR_BASE_URL']:
        pair_base = urlsplit(app.config['MAGIC_PAIR_BASE_URL'])
        if (pair_base.scheme not in ({'https'} if production else {'http', 'https'})
                or not pair_base.hostname or pair_base.username or pair_base.password
                or pair_base.query or pair_base.fragment or pair_base.path):
            raise RuntimeError('MAGIC_PAIR_BASE_URL должен содержать только адрес сервера и порт')

    def oauth_ready():
        return bool(app.config['YANDEX_CLIENT_ID'] and app.config['YANDEX_CLIENT_SECRET'])

    def csrf_token():
        if 'csrf_token' not in session:
            session['csrf_token'] = secrets.token_urlsafe(32)
        return session['csrf_token']

    app.jinja_env.globals['csrf_token'] = csrf_token

    workshop = register_workshop(app, csrf_token)

    @app.after_request
    def response_headers(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data: blob:; connect-src 'self'; font-src 'self'; "
            "worker-src 'self'; media-src 'self' blob:; "
            "object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
        )
        response.headers['Permissions-Policy'] = 'camera=(), microphone=()'
        if request.endpoint == 'magic_preview':
            response.headers['X-Frame-Options'] = 'SAMEORIGIN'
            response.headers['Content-Security-Policy'] = response.headers['Content-Security-Policy'].replace(
                "frame-ancestors 'none'", "frame-ancestors 'self'"
            )
        if request.endpoint in ('magic', 'magic_phone'):
            host = request.host
            if re.fullmatch(r'[A-Za-z0-9.\-:\[\]]+', host):
                scheme = 'wss' if request.is_secure or production else 'ws'
                response.headers['Content-Security-Policy'] = response.headers['Content-Security-Policy'].replace(
                    "connect-src 'self'", f"connect-src 'self' {scheme}://{host}"
                )
        if request.path.startswith(('/magic', '/auth')):
            response.headers['Cache-Control'] = 'no-store'
        if production:
            response.headers['Strict-Transport-Security'] = 'max-age=31536000'
        return response

    @app.get('/')
    def index():
        return render_template('index.html')

    @app.get('/magic')
    def magic():
        return render_template('magic.html', user=session.get('user'), oauth_ready=oauth_ready(), themes=THEMES)

    @app.get('/auth/yandex')
    def yandex_login():
        if not oauth_ready():
            flash('Вход через Яндекс ещё не подключён. Владелец сайта должен завершить настройку.', 'error')
            return redirect(url_for('magic'))
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
        session['oauth'] = {'state': state, 'verifier': verifier, 'created': time.time()}
        parameters = {
            'response_type': 'code',
            'client_id': app.config['YANDEX_CLIENT_ID'],
            'redirect_uri': app.config['PUBLIC_BASE_URL'] + url_for('yandex_callback'),
            'scope': 'login:info',
            'state': state,
            'code_challenge': challenge,
            'code_challenge_method': 'S256',
        }
        return redirect('https://oauth.yandex.ru/authorize?' + urlencode(parameters))

    @app.get('/auth/yandex/callback')
    def yandex_callback():
        pending = session.pop('oauth', None)
        state = request.args.get('state', '')
        if (not pending or not state or not state.isascii()
                or not secrets.compare_digest(pending['state'], state)
                or not 0 <= time.time() - pending['created'] <= 600):
            flash('Время входа истекло или ссылка недействительна. Попробуйте войти снова.', 'error')
            return redirect(url_for('magic'))
        if request.args.get('error') or not request.args.get('code'):
            flash('Вход отменён. Попробуйте ещё раз, когда будете готовы.', 'error')
            return redirect(url_for('magic'))
        if not oauth_ready():
            abort(503)
        try:
            token_response = requests.post(
                'https://oauth.yandex.ru/token',
                data={
                    'grant_type': 'authorization_code',
                    'code': request.args['code'],
                    'code_verifier': pending['verifier'],
                    'client_id': app.config['YANDEX_CLIENT_ID'],
                    'client_secret': app.config['YANDEX_CLIENT_SECRET'],
                },
                timeout=15,
            )
            token_response.raise_for_status()
            token = token_response.json()['access_token']
            profile_response = requests.get(
                'https://login.yandex.ru/info',
                params={'format': 'json'},
                headers={'Authorization': f'OAuth {token}'},
                timeout=15,
            )
            profile_response.raise_for_status()
            profile = profile_response.json()
            if not profile.get('id') or (
                profile.get('client_id') and profile['client_id'] != app.config['YANDEX_CLIENT_ID']
            ):
                raise ValueError('Некорректный профиль')
            name = profile.get('first_name') or profile.get('display_name') or profile.get('login') or 'Исследователь'
            session.clear()
            session.rotate = True
            session.permanent = True
            session['user'] = {'id': str(profile['id']), 'name': str(name)[:48]}
            # OAuth-токен использован только на сервере и не сохраняется в cookie.
        except (requests.RequestException, ValueError, KeyError, TypeError):
            app.logger.warning('Не удалось завершить вход через Яндекс; подробности и токены не записаны.')
            flash('Яндекс сейчас не ответил. Попробуйте войти ещё раз.', 'error')
        return redirect(url_for('magic'))

    @app.post('/auth/logout')
    def logout():
        submitted = request.form.get('csrf_token', '')
        expected = session.get('csrf_token', '')
        if not expected or not submitted.isascii() or not secrets.compare_digest(submitted, expected):
            abort(400)
        with workshop.lock:
            world = workshop.worlds.pop(session.identifier, None)
            if world:
                world['phone'] = world['pair'] = None
        session.clear()
        return redirect(url_for('magic'))

    return app


app = create_app()

if __name__ == '__main__':
    app.run(host=os.getenv('MAGIC_BIND', '127.0.0.1'), port=5000)
