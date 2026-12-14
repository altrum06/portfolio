import time
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import requests

from app import create_app


class PortfolioTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app({
            'TESTING': True,
            'SECRET_KEY': 'test-only-secret-key-not-for-production',
            'YANDEX_CLIENT_ID': 'test-client',
            'YANDEX_CLIENT_SECRET': 'test-client-secret',
        })
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app.instance_path = folder.name
        self.client = self.app.test_client()

    def begin_login(self):
        response = self.client.get('/auth/yandex')
        return parse_qs(urlsplit(response.location).query)['state'][0]

    def test_portfolio_and_assets(self):
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'href="/magic"', response.data)
        for path in ('style.css', 'profile.jpg', 'favicon.svg', 'magic.css'):
            with self.client.get('/static/' + path) as asset_response:
                self.assertEqual(asset_response.status_code, 200)
        # Произвольные файлы и настройки не доступны через сервер.
        for path in ('/.env', '/app.py', '/instance/session.key', '/static/../app.py'):
            self.assertEqual(self.client.get(path).status_code, 404)

    def test_anonymous_gate(self):
        response = self.client.get('/magic')
        self.assertIn('Войти с Яндекс ID', response.text)
        self.assertNotIn('id="preview"', self.client.get('/magic').text)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')

    def test_magic_loads_protected_workshop_after_login(self):
        self.assertEqual(self.client.get('/magic/preview').status_code, 401)
        with self.client.session_transaction() as session:
            session['user'] = {'id': '123', 'name': 'Адам'}
        response = self.client.get('/magic')
        self.assertIn('id="preview"', response.text)
        self.assertIn('/static/behind/desktop.mjs', response.text)
        self.assertEqual(response.headers['Permissions-Policy'], 'camera=(), microphone=()')
        preview = self.client.get('/magic/preview')
        self.assertIn('id="hero-title"', preview.text)
        self.assertEqual(preview.headers['X-Frame-Options'], 'SAMEORIGIN')

    def test_retired_experiments_are_unavailable(self):
        for path in ('/magic/mirror', '/static/magic.js', '/static/twin/main.mjs',
                     '/static/map/tiles/12/2392/1190.pbf', '/static/office.js'):
            self.assertEqual(self.client.get(path).status_code, 404)
        for path in ('/magic/dialogue', '/magic/projects/generate'):
            self.assertEqual(self.client.post(path).status_code, 404)
        self.assertEqual(self.client.post('/magic').status_code, 405)

    def test_missing_credentials_no_fake_login(self):
        self.app.config['YANDEX_CLIENT_SECRET'] = ''
        self.assertIn('Вход скоро появится', self.client.get('/magic').text)
        self.assertEqual(self.client.get('/auth/yandex').location, '/magic')
        with self.client.session_transaction() as session:
            self.assertNotIn('user', session)

    def test_authorize_uses_state_pkce_and_minimal_scope(self):
        response = self.client.get('/auth/yandex')
        parsed = urlsplit(response.location)
        query = parse_qs(parsed.query)
        self.assertEqual(parsed.netloc, 'oauth.yandex.ru')
        self.assertEqual(query['scope'], ['login:info'])
        self.assertEqual(query['code_challenge_method'], ['S256'])
        self.assertEqual(query['redirect_uri'], ['http://127.0.0.1:5000/auth/yandex/callback'])
        self.assertGreater(len(query['state'][0]), 30)
        self.assertNotIn('test-client-secret', response.location)

    @patch('app.requests.post')
    def test_invalid_or_missing_state_never_contacts_provider(self, post):
        self.begin_login()
        for query in ('code=abc&state=wrong', 'code=abc'):
            self.client.get('/auth/yandex/callback?' + query)
        post.assert_not_called()
        self.assertNotIn('id="preview"', self.client.get('/magic').text)

    @patch('app.requests.post')
    def test_expired_state(self, post):
        state = self.begin_login()
        with self.client.session_transaction() as session:
            pending = session['oauth']
            pending['created'] = time.time() - 601
            session['oauth'] = pending
        self.client.get('/auth/yandex/callback?code=abc&state=' + state)
        post.assert_not_called()

    @patch('app.requests.post')
    def test_cancelled_authorization(self, post):
        state = self.begin_login()
        self.client.get('/auth/yandex/callback?error=access_denied&state=' + state)
        post.assert_not_called()
        self.assertIn('Вход отменён', self.client.get('/magic').text)

    @patch('app.requests.get')
    @patch('app.requests.post')
    def test_successful_login_and_single_use_callback(self, post, get):
        post.return_value = Mock(json=lambda: {'access_token': 'private-oauth-token'})
        get.return_value = Mock(json=lambda: {'id': '123', 'first_name': 'Адам', 'client_id': 'test-client'})
        state = self.begin_login()
        response = self.client.get('/auth/yandex/callback?code=abc&state=' + state)
        self.assertEqual(response.location, '/magic')
        self.assertEqual(get.call_args.kwargs['headers']['Authorization'], 'OAuth private-oauth-token')
        self.assertIn('code_verifier', post.call_args.kwargs['data'])
        with self.client.session_transaction() as session:
            self.assertEqual(session['user'], {'id': '123', 'name': 'Адам'})
            self.assertNotIn('oauth', session)
            self.assertNotIn('private-oauth-token', str(dict(session)))
        page = self.client.get('/magic')
        self.assertIn('id="preview"', page.text)
        self.assertIn('Адам · Яндекс ID', page.text)
        self.client.get('/auth/yandex/callback?code=abc&state=' + state)
        self.assertEqual(post.call_count, 1)

    @patch('app.requests.post', side_effect=requests.Timeout)
    def test_provider_failure_has_no_authenticated_session(self, post):
        state = self.begin_login()
        self.client.get('/auth/yandex/callback?code=abc&state=' + state)
        response = self.client.get('/magic')
        self.assertNotIn('id="preview"', response.text)
        self.assertIn('Яндекс сейчас не ответил', response.text)

    @patch('app.requests.get')
    @patch('app.requests.post')
    def test_rejects_profile_for_another_client(self, post, get):
        post.return_value = Mock(json=lambda: {'access_token': 'private-oauth-token'})
        get.return_value = Mock(json=lambda: {'id': '123', 'client_id': 'another-client'})
        state = self.begin_login()
        self.client.get('/auth/yandex/callback?code=abc&state=' + state)
        self.assertNotIn('id="preview"', self.client.get('/magic').text)

    def test_logout_requires_csrf_and_clears_session(self):
        with self.client.session_transaction() as session:
            session['user'] = {'id': '123', 'name': 'Адам'}
        self.assertEqual(self.client.get('/auth/logout').status_code, 405)
        self.assertEqual(self.client.post('/auth/logout').status_code, 400)
        self.client.get('/magic')
        with self.client.session_transaction() as session:
            token = session['csrf_token']
        self.assertEqual(self.client.post('/auth/logout', data={'csrf_token': token}).status_code, 302)
        self.assertNotIn('id="preview"', self.client.get('/magic').text)

    def test_server_session_rotation_and_logout(self):
        with self.client.session_transaction() as session:
            session['user'] = {'id': 'private-yandex-identifier', 'name': 'Адам'}
        old_cookie = self.client.get_cookie('session').value
        self.assertRegex(old_cookie, r'^[A-Za-z0-9_-]{43}$')
        html = self.client.get('/magic').text
        self.assertNotIn('private-yandex-identifier', html)
        with self.client.session_transaction() as session:
            token = session['csrf_token']
            session.rotate = True
        new_cookie = self.client.get_cookie('session').value
        self.assertNotEqual(old_cookie, new_cookie)
        old_client = self.app.test_client()
        old_client.set_cookie('session', old_cookie)
        self.assertNotIn('id="preview"', old_client.get('/magic').text)
        self.client.post('/auth/logout', data={'csrf_token': token})
        old_client.set_cookie('session', new_cookie)
        self.assertNotIn('id="preview"', old_client.get('/magic').text)

    def test_profile_name_is_escaped(self):
        with self.client.session_transaction() as session:
            session['user'] = {'id': '123', 'name': '<script>alert(1)</script>'}
        response = self.client.get('/magic')
        self.assertNotIn('<script>alert(1)</script>', response.text)
        self.assertIn('&lt;script&gt;', response.text)
        self.assertIn("script-src 'self'", response.headers['Content-Security-Policy'])


if __name__ == '__main__':
    unittest.main()
