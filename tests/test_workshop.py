import unittest
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from app import create_app

class WorkshopTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = create_app({'TESTING': True, 'SECRET_KEY': 'workshop-test-signing-key-example',
                               'MAGIC_PAIR_BASE_URL': 'http://192.168.1.9:5000'})
        self.app.instance_path = folder.name
        self.desktop = self.app.test_client()
        self.phone = self.app.test_client()
        self.other = self.app.test_client()
        for client, user in ((self.desktop, 'owner'), (self.other, 'other')):
            with client.session_transaction() as session:
                session['user'] = {'id': user, 'name': user}
        self.headers = {'X-CSRF-Token': self.desktop.get('/magic/state').json['csrf']}

    def pair(self):
        response = self.desktop.post('/magic/pair', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertIn('image/svg+xml', self.desktop.get(response.json['qr']).content_type)
        return urlsplit(response.json['url']).fragment

    def test_single_use_pair_requires_approval_and_isolated_commands(self):
        token = self.pair()
        self.assertEqual(self.phone.post('/magic/pair/claim', json={'token':token}).status_code, 200)
        self.assertEqual(self.other.post('/magic/pair/claim', json={'token':token}).status_code, 409)
        headers = {'X-CSRF-Token': self.phone.get('/magic/state?device=phone').json['csrf']}
        path = '/magic/command?device=phone'
        self.assertEqual(self.phone.post(path, headers=headers, json={'operation':'photo'}).status_code, 403)
        self.assertEqual(self.desktop.post('/magic/phone/access', headers=self.headers,
                                          json={'action':'approve'}).status_code, 200)
        self.assertEqual(self.phone.post(path, headers=headers, json={'operation':'theme','argument':'bad'}).status_code, 400)
        self.assertEqual(self.phone.post(path, headers=headers, json={'operation':'photo'}).status_code, 200)
        self.assertFalse(self.other.get('/magic/state').json['state']['view']['photo'])
        self.assertTrue(self.desktop.get('/magic/state').json['state']['view']['photo'])
        self.desktop.post('/auth/logout', data={'csrf_token':self.headers['X-CSRF-Token']})
        self.assertEqual(self.phone.post(path, headers=headers, json={'operation':'restore'}).status_code, 401)

    def test_theme_changes_apply_in_one_response_and_leave_portfolio_untouched(self):
        for theme in ('minimal', 'japanese', 'blueprint', 'retro', 'desktop', 'original'):
            self.assertEqual(self.commit('theme', theme)['view']['theme'], theme)
        portfolio = self.desktop.get('/').text
        self.assertNotIn('behind/preview.css', portfolio)
        self.assertNotIn('data-layout=', portfolio)

    def test_direct_changes_require_csrf_and_invalid_input_does_not_change_view(self):
        path = '/magic/command'
        self.assertEqual(self.desktop.post(path, json={'operation': 'photo'}).status_code, 403)
        response = self.desktop.post(path, headers=self.headers,
                                     json={'operation': 'edit_intro', 'argument': 'x' * 241})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.desktop.get('/magic/state').json['state']['view']['intro'], '')

    def test_edit_content_and_import_preset(self):
        initial = self.desktop.get('/magic/state').json['state']['view']
        edited = self.commit('edit_intro', 'Текст для первого экрана')
        self.assertEqual(edited['view']['intro'], 'Текст для первого экрана')
        edited = self.commit('visibility', ['projects', 'education'])
        self.assertEqual(edited['view']['hiddenSections'], ['education', 'projects'])
        preset = {'format': 'behind-the-web', 'version': 1, 'view': edited['view']}
        self.assertEqual(self.commit('restore')['view'], initial)
        self.assertEqual(self.commit('import_view', preset)['view'], preset['view'])
        self.assertEqual(self.commit('undo')['view'], initial)
        invalid = preset | {'view': preset['view'] | {'hiddenSections': ['home']}}
        result = self.desktop.post('/magic/command', headers=self.headers,
                                   json={'operation': 'import_view', 'argument': invalid})
        self.assertEqual(result.status_code, 400)
        self.assertEqual(self.desktop.get('/magic/state').json['state']['view'], initial)

    def commit(self, operation, argument=None):
        response = self.desktop.post('/magic/command', headers=self.headers,
                                    json={'operation': operation, 'argument': argument})
        self.assertEqual(response.status_code, 200)
        return response.json['state']

    def test_versions_preserve_content_and_support_undo_redo_and_restore(self):
        title = 'Мой раздел'
        self.commit('edit_section', {'title': title, 'text': 'Заметки'})
        self.commit('accent', 'mint')
        saved = self.desktop.post('/magic/command', headers=self.headers,
                                  json={'operation': 'save_version', 'argument': 'Вариант A'}).json['state']
        self.assertEqual(self.commit('undo')['view']['accent'], 'standard')
        self.assertEqual(self.commit('redo')['view']['accent'], 'mint')
        self.assertTrue(self.commit('showcase')['view']['projectsFirst'])
        view = self.commit('load_version', saved['versions'][0]['id'])['view']
        self.assertEqual(view['sectionTitle'], title)
        self.assertFalse(view['projectsFirst'])
        self.assertTrue(view['section'])
        self.assertTrue(self.commit('restore')['undo'])

    def test_same_theme_preserves_redo_until_a_different_change(self):
        self.commit('theme', 'minimal')
        self.commit('theme', 'japanese')
        state = self.commit('undo')
        self.assertTrue(state['redo'])
        same = self.commit('theme', 'minimal')
        self.assertEqual(same['rev'], state['rev'])
        self.assertTrue(same['redo'])
        self.assertFalse(self.commit('accent', 'mint')['redo'])
