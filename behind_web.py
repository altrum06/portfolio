"""Private workshop state and phone pairing for MAGIC."""
import copy
import hmac
import io
import ipaddress
import json
import re
import secrets
import socket
import subprocess
import time
from collections import deque
from contextlib import closing
from threading import RLock
from urllib.parse import urlsplit

import qrcode
from flask import abort, jsonify, render_template, request, session, url_for
from flask_sock import Sock
from simple_websocket import ConnectionClosed
from werkzeug.exceptions import Unauthorized

THEMES = {
    'original': 'Оригинал',
    'minimal': 'Журнал',
    'japanese': 'Тушь и киноварь',
    'blueprint': 'Чертёж',
    'retro': 'Неоновый экран',
    'desktop': 'Стеклянный интерфейс',
}
ACCENTS = {'standard': 'Тема', 'copper': 'Медь', 'mint': 'Мята', 'violet': 'Лаванда'}
TOGGLES = {'photo': 'photo', 'section': 'section', 'decor': 'decor', 'layout': 'projectsFirst'}
VISIBILITY = ('education', 'skills', 'projects')
ORIGINAL = {
    'theme': 'original', 'photo': False, 'section': False, 'decor': False,
    'accent': 'standard', 'projectsFirst': False, 'sectionTitle': 'Рабочая мастерская',
    'sectionText': 'Этот раздел добавлен в рабочую копию портфолио.',
    'intro': '', 'hiddenSections': [],
}


def short_text(value, limit, required=True):
    if not isinstance(value, str) or len(value) > limit:
        abort(400, 'Проверь длину текста')
    cleaned = ' '.join(value.split())
    if required and not cleaned:
        abort(400, 'Заполни название')
    return cleaned


def hidden_sections(value):
    if not isinstance(value, list) or len(value) > len(VISIBILITY):
        abort(400, 'Некорректный список разделов')
    if any(item not in VISIBILITY for item in value):
        abort(400, 'Неизвестный раздел')
    return [item for item in VISIBILITY if item in value]


def read_preset(payload):
    if (not isinstance(payload, dict) or type(payload.get('version')) is not int
            or payload['version'] != 1 or payload.get('format') != 'behind-the-web'):
        abort(400, 'Файл не является настройками Behind the Web')
    view = payload.get('view')
    if not isinstance(view, dict) or view.keys() != ORIGINAL.keys():
        abort(400, 'Неполный набор настроек')
    for key, values in [('theme', THEMES), ('accent', ACCENTS)]:
        if not isinstance(view[key], str) or view[key] not in values:
            abort(400, 'Неизвестное оформление')
    for key in ('photo', 'section', 'decor', 'projectsFirst'):
        if not isinstance(view[key], bool):
            abort(400, 'Некорректные настройки компоновки')
    return ORIGINAL | view | {
        'sectionTitle': short_text(view['sectionTitle'], 64),
        'sectionText': short_text(view['sectionText'], 350, required=False),
        'intro': short_text(view['intro'], 240, required=False),
        'hiddenSections': hidden_sections(view['hiddenSections']),
    }


def local_pair_address():
    try:
        routes = subprocess.run(['ip', '-j', '-4', 'route', 'show', 'default'], capture_output=True,
                                text=True, check=True, timeout=.6)
        candidates = [route for route in json.loads(routes.stdout) if route.get('gateway') and route.get('prefsrc')]
        candidates.sort(key=lambda route: (not route.get('dev', '').startswith(('wl', 'wlan')), route.get('metric', 0)))
        for route in candidates:
            address = ipaddress.ip_address(route['prefsrc'])
            if address.is_private and not address.is_loopback:
                return address
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(('192.0.2.1', 9))
            address = ipaddress.ip_address(probe.getsockname()[0])
        if address.is_private and not address.is_loopback:
            return address
    except OSError:
        pass
    return None


class Workshop:
    def __init__(self):
        self.lock = RLock()
        self.worlds = {}

    def world(self, owner):
        now = time.time()
        for key in [key for key, world in self.worlds.items() if now - world['seen'] > 28800]:
            del self.worlds[key]
        return self.worlds.setdefault(owner, {
            'view': ORIGINAL.copy(),
            'history': [ORIGINAL.copy()], 'cursor': 0, 'versions': [],
            'pair': None, 'phone': None,
            'requests': deque(), 'seen': now, 'rev': 0, 'epoch': secrets.token_hex(8),
        })

    @staticmethod
    def changed(world):
        world['rev'] += 1
        world['seen'] = time.time()

    def snapshot(self, world, pending=False):
        if pending:
            return {'view': copy.deepcopy(ORIGINAL), 'rev': world['rev'], 'epoch': world['epoch'],
                    'phone': 'pending', 'versions': [], 'undo': False, 'redo': False}
        phone = world['phone']
        pairing = 'none'
        if phone and phone['expires'] > time.time():
            pairing = 'pending' if not phone['approved'] else 'connected' if phone['sockets'] else 'reconnecting'
        versions = [{'id': item['id'], 'name': item['name'], 'theme': item['view']['theme']}
                    for item in world['versions']]
        return copy.deepcopy({key: world[key] for key in
            ('view', 'rev', 'epoch')}) | {
                'phone': pairing, 'versions': versions, 'undo': world['cursor'] > 0,
                'redo': world['cursor'] < len(world['history']) - 1,
            }

    def command(self, world, payload):
        now = time.monotonic()
        arrivals = world['requests']
        while arrivals and arrivals[0] < now - 5:
            arrivals.popleft()
        if len(arrivals) >= 30:
            abort(429, 'Слишком много изменений. Повтори через несколько секунд.')
        arrivals.append(now)

        operation = payload.get('operation')
        argument = payload.get('argument')
        if not isinstance(operation, str):
            abort(400, 'Неизвестная настройка')

        if operation in ('undo', 'redo'):
            cursor = world['cursor'] + (-1 if operation == 'undo' else 1)
            if not 0 <= cursor < len(world['history']):
                abort(409, 'Достигнут край истории изменений')
            world['cursor'] = cursor
            world['view'] = world['history'][cursor]
        elif operation == 'save_version':
            name = short_text(argument, 48)
            if len(world['versions']) >= 8:
                abort(409, 'Удали одну из восьми сохранённых версий')
            world['versions'].append({'id': secrets.token_hex(8), 'name': name, 'view': world['view']})
        elif operation == 'delete_version':
            version = self.find_version(world, argument)
            world['versions'].remove(version)
        else:
            view = self.update_view(world, operation, argument)
            if view == world['view']:
                return
            world['history'] = [*world['history'][:world['cursor'] + 1], view][-24:]
            world['cursor'] = len(world['history']) - 1
            world['view'] = view
        self.changed(world)

    @staticmethod
    def find_version(world, version_id):
        version = next((item for item in world['versions'] if item['id'] == version_id), None)
        if version is None:
            abort(404, 'Версия не найдена')
        return version

    def update_view(self, world, operation, argument):
        view = world['view']
        if operation in TOGGLES:
            key = TOGGLES[operation]
            return view | {key: not view[key]}
        if operation in ('theme', 'accent'):
            values = THEMES if operation == 'theme' else ACCENTS
            if not isinstance(argument, str) or argument not in values:
                abort(400, 'Неизвестное оформление')
            return view | {operation: argument}
        if operation == 'edit_section':
            if not isinstance(argument, dict):
                abort(400, 'Заполни форму раздела')
            return view | {'section': True, 'sectionTitle': short_text(argument.get('title'), 64),
                           'sectionText': short_text(argument.get('text'), 350, required=False)}
        if operation == 'edit_intro':
            return view | {'intro': short_text(argument, 240, required=False)}
        if operation == 'visibility':
            return view | {'hiddenSections': hidden_sections(argument)}
        if operation == 'showcase':
            return view | {'theme': 'blueprint', 'projectsFirst': True, 'photo': True, 'decor': True,
                           'hiddenSections': [key for key in view['hiddenSections'] if key != 'projects']}
        if operation == 'restore':
            return ORIGINAL.copy()
        if operation == 'load_version':
            return self.find_version(world, argument)['view']
        if operation == 'import_view':
            return read_preset(argument)
        abort(400, 'Неизвестная настройка')


def register_workshop(app, csrf_token):
    workshop = Workshop()
    sock = Sock(app)
    app.config['SOCK_SERVER_OPTIONS'] = {'ping_interval': 20, 'max_message_size': 1024}

    def owner_live(owner):
        with closing(app.session_interface.connect(app)) as db:
            return db.execute('SELECT 1 FROM sessions WHERE key=? AND expires>?',
                              (app.session_interface.digest(owner), time.time())).fetchone() is not None

    def desktop():
        if not session.get('user') or not session.identifier:
            abort(401, 'Войди через Яндекс ID')
        return session.identifier

    def valid_phone(ticket):
        if not re.fullmatch(r'[\w-]{43}', ticket or '', re.ASCII):
            return None, None
        for owner, world in workshop.worlds.items():
            phone = world['phone']
            if phone and phone['expires'] > time.time() and hmac.compare_digest(phone['ticket'], ticket):
                if owner_live(owner):
                    return owner, phone
        return None, None

    def identity():
        if request.args.get('device') != 'phone' and session.get('user') and session.identifier:
            return session.identifier, None
        owner, phone = valid_phone(request.cookies.get('magic_phone'))
        if not owner:
            abort(401, 'Телефон не подключён')
        return owner, phone

    def require_csrf(expected):
        value = request.headers.get('X-CSRF-Token', '')
        if not expected or not value.isascii() or not hmac.compare_digest(expected, value):
            abort(403, 'Обнови страницу')

    def body():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            abort(400, 'Некорректные данные')
        return data

    def pair_base():
        base = app.config['PUBLIC_BASE_URL']
        configured = app.config.get('MAGIC_PAIR_BASE_URL')
        if configured:
            return configured
        parsed = urlsplit(base)
        if parsed.hostname not in ('localhost', '127.0.0.1', '::1'):
            return base
        address = local_pair_address()
        return f'http://{address}:{parsed.port or 5000}' if address else base

    @app.get('/magic/preview')
    def magic_preview():
        desktop()
        return render_template('index.html', workshop_preview=True)

    @app.get('/magic/phone')
    def magic_phone():
        return render_template('magic_phone.html', themes=THEMES)

    @app.get('/magic/state')
    def magic_state():
        with workshop.lock:
            owner, phone = identity()
            return jsonify(state=workshop.snapshot(workshop.world(owner), bool(phone and not phone['approved'])),
                           csrf=phone['csrf'] if phone else csrf_token())

    @app.post('/magic/pair')
    def magic_pair():
        with workshop.lock:
            owner = desktop()
            require_csrf(session.get('csrf_token'))
            world = workshop.world(owner)
            if world['pair'] and world['pair']['expires'] > time.time() + 114:
                abort(429, 'QR-код уже создан')
            token = secrets.token_urlsafe(32)
            target = pair_base() + url_for('magic_phone') + '#' + token
            world['pair'] = {'token': token, 'expires': time.time() + 120, 'url': target}
            return jsonify(url=target,
                           qr=url_for('magic_qr'), valid_for=120)

    @app.get('/magic/pair/qr')
    def magic_qr():
        with workshop.lock:
            pair = workshop.world(desktop())['pair']
            if not pair or pair['expires'] <= time.time():
                abort(404)
            target = pair['url']
        from qrcode.image.svg import SvgPathImage
        image = qrcode.make(target, image_factory=SvgPathImage, border=4)
        stream = io.BytesIO()
        image.save(stream)
        return app.response_class(stream.getvalue(), mimetype='image/svg+xml')

    @app.post('/magic/pair/claim')
    def magic_claim():
        token = body().get('token')
        if not isinstance(token, str) or not re.fullmatch(r'[\w-]{43}', token, re.ASCII):
            abort(400, 'Неверный код')
        with workshop.lock:
            for owner, world in workshop.worlds.items():
                pair = world['pair']
                if pair and pair['expires'] > time.time() and hmac.compare_digest(pair['token'], token) and owner_live(owner):
                    world['pair'] = None
                    ticket = secrets.token_urlsafe(32)
                    world['phone'] = {'ticket': ticket, 'csrf': secrets.token_urlsafe(32), 'approved': False,
                                      'expires': time.time() + 120, 'sockets': 0}
                    workshop.changed(world)
                    response = jsonify(ok=True)
                    response.set_cookie('magic_phone', ticket, max_age=28800, httponly=True,
                                        secure=request.is_secure or app.config['SESSION_COOKIE_SECURE'],
                                        samesite='Strict', path='/magic')
                    return response
            abort(409, 'Код уже использован или истёк')

    @app.post('/magic/phone/access')
    def magic_phone_access():
        with workshop.lock:
            world = workshop.world(desktop())
            require_csrf(session.get('csrf_token'))
            action = body().get('action')
            if action == 'approve' and world['phone'] and world['phone']['expires'] > time.time():
                world['phone'].update(approved=True, expires=time.time() + 28800)
            elif action == 'disconnect':
                world['phone'] = None
                world['pair'] = None
            else:
                abort(409, 'Нет запроса на подключение')
            workshop.changed(world)
            return jsonify(state=workshop.snapshot(world))

    @app.post('/magic/command')
    def magic_command():
        with workshop.lock:
            owner, phone = identity()
            if phone and not phone['approved']:
                abort(403, 'Подтверди подключение на компьютере')
            require_csrf(phone['csrf'] if phone else session.get('csrf_token'))
            world = workshop.world(owner)
            workshop.command(world, body())
            return jsonify(state=workshop.snapshot(world))

    @sock.route('/magic/live')
    def magic_live(ws):
        origin = request.headers.get('Origin', '')
        if urlsplit(origin).netloc != request.host:
            ws.close(reason=1008)
            return
        with workshop.lock:
            try:
                owner, phone = identity()
            except Unauthorized:
                ws.close(reason=1008)
                return
            world = workshop.world(owner)
            if phone:
                if phone['sockets'] >= 2:
                    ws.close(reason=1008)
                    return
                phone['sockets'] += 1
                workshop.changed(world)
        last = None
        try:
            while ws.connected:
                with workshop.lock:
                    if not owner_live(owner) or (phone and (
                            world['phone'] is not phone or phone['expires'] <= time.time())):
                        break
                    packet = app.json.dumps(workshop.snapshot(world, bool(phone and not phone['approved'])))
                if packet != last:
                    ws.send(packet)
                    last = packet
                if ws.receive(timeout=.33) is not None:
                    ws.close(reason=1008)
                    break
        except ConnectionClosed:
            pass
        finally:
            with workshop.lock:
                if phone:
                    phone['sockets'] -= 1
                    workshop.changed(world)

    return workshop
