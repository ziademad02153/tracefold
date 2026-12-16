"""Export of approved tests, profile unlocking and refusal of requests from other sites."""
import base64
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import create_engine, update

from execution_core.contracts import ProviderError, Snapshot
from execution_core.service import ExecutionService
from tests.test_repository_suites import SuiteContractProvider


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.project = base / 'project'
        self.project.mkdir()
        self.exports = base / 'exported'
        self.engine = create_engine('sqlite:///' + str(base / 'store.db'))
        self.source = Snapshot('owner/repo', 'a' * 40, self.project, 'hash', 1)
        self.provider = SuiteContractProvider()
        self.provider.failing = False
        self.local = {}
        snapshots = lambda repo, ref: self.source
        snapshots.local_resolver = lambda repo: self.local.get(repo)
        self.service = ExecutionService(self.engine, {self.provider.id: self.provider}, snapshots, export_root=self.exports)
        self.profile = self.service.create('owner/repo', 'main', self.provider.id, {'device_suite': 'screen'})
        self.service.prepare(self.profile['id'], self.profile['profile_hash'])
        self.suite = self.service.generate_suite(self.profile['id'], self.profile['profile_hash'], {'selection': ['screen'], 'intent': 'Total is 80'})

    def tearDown(self):
        self.engine.dispose()
        self.temp.cleanup()

    def approve(self):
        return self.service.approve_suite(self.suite['id'], self.suite['suite_hash'])

    def test_drafts_are_never_exported(self):
        with self.assertRaises(ProviderError) as raised:
            self.service.export_suite_local(self.suite['id'])
        self.assertIn('approved', str(raised.exception))
        with self.assertRaises(ProviderError):
            self.service.export_suite_github(self.suite['id'], token='t')
        self.assertFalse(self.exports.exists())

    def test_github_projects_export_to_the_tracefold_folder_keeping_paths(self):
        self.approve()
        result = self.service.export_suite_local(self.suite['id'])
        written = self.exports / 'owner' / 'repo' / 'checks' / 'contract.feature'
        self.assertEqual(written.read_text(encoding='utf-8'), 'Then the total is 80')
        self.assertEqual(result['files'], [str(written.resolve())])
        again = self.service.export_suite_local(self.suite['id'])
        self.assertEqual((again['files'], again['unchanged']), ([], ['checks/contract.feature']))

    def test_local_projects_export_into_their_folder_and_never_overwrite(self):
        self.local['owner/repo'] = str(self.project)
        self.approve()
        mine = self.project / 'checks' / 'contract.feature'
        mine.parent.mkdir()
        mine.write_text('my own file', encoding='utf-8')
        with self.assertRaises(ProviderError) as raised:
            self.service.export_suite_local(self.suite['id'])
        self.assertIn('checks/contract.feature', str(raised.exception))
        self.assertEqual(mine.read_text(encoding='utf-8'), 'my own file')
        mine.unlink()
        self.service.export_suite_local(self.suite['id'])
        self.assertEqual(mine.read_text(encoding='utf-8'), 'Then the total is 80')

    def test_unsafe_paths_and_relative_targets_are_refused(self):
        self.approve()
        with self.assertRaises(ProviderError):
            self.service.export_suite_local(self.suite['id'], 'relative/folder')
        with self.engine.begin() as connection:
            row = connection.execute(self.service.suites.select()).one()
            files = [{'path': '../outside.c', 'content': 'x'}]
            connection.execute(update(self.service.suites).values(payload={**row.payload, 'files': files}))
        with self.assertRaises(ProviderError):
            self.service.export_suite_local(self.suite['id'])
        self.assertFalse((Path(self.temp.name) / 'outside.c').exists())

    def test_github_export_uses_real_paths_and_honest_description(self):
        self.approve()
        self.service.run(self.profile['id'], self.profile['profile_hash'], self.suite['id'], self.suite['suite_hash'])
        calls = []

        def github(method, url, token, body=None, seconds=20):
            calls.append((method, url, body))
            if method == 'GET' and url.endswith('/repos/owner/repo'):
                return 200, {'default_branch': 'main'}
            if '/git/ref/heads/' in url:
                return 200, {'object': {'sha': 'b' * 40}}
            if url.endswith('/git/refs'):
                return 201, {}
            if method == 'GET' and '/contents/' in url:
                return 404, {'message': 'Not Found'}
            if method == 'PUT':
                return 201, {}
            if url.endswith('/pulls'):
                return 201, {'html_url': 'https://github.com/owner/repo/pull/7', 'number': 7}
            raise AssertionError(url)

        with patch.object(ExecutionService, '_github_call', side_effect=github):
            result = self.service.export_suite_github(self.suite['id'], token='t')
        self.assertEqual(result['pr_number'], 7)
        put = next(c for c in calls if c[0] == 'PUT')
        self.assertTrue(put[1].endswith('/contents/checks/contract.feature'))
        self.assertEqual(base64.b64decode(put[2]['content']).decode(), 'Then the total is 80')
        pull = next(c for c in calls if c[1].endswith('/pulls'))
        self.assertNotIn('100%', pull[2]['title'] + pull[2]['body'])
        self.assertIn('2 passed, 0 failed', pull[2]['body'])

    def test_github_failures_become_plain_messages(self):
        self.approve()
        with patch.object(ExecutionService, '_github_call', return_value=(403, {'message': 'Resource not accessible'})):
            with self.assertRaises(ProviderError) as raised:
                self.service.export_suite_github(self.suite['id'], token='t')
        self.assertIn('403', str(raised.exception))
        local = self.service.create('local/folder', 'local', self.provider.id, {'device_suite': 'screen'})
        self.assertTrue(local['id'])
        with self.engine.begin() as connection:
            connection.execute(update(self.service.suites).values(repo='local/folder'))
        with self.assertRaises(ProviderError) as raised:
            self.service.export_suite_github(self.suite['id'], token='t')
        self.assertIn('folder', str(raised.exception))

    def test_unlock_releases_only_busy_profiles_and_invalidates_the_old_claim(self):
        with self.engine.begin() as connection:
            connection.execute(update(self.service.profiles).values(state='running', token='old'))
        released = self.service.unlock_profile(self.profile['id'])
        self.assertEqual(released['state'], 'ready')
        with self.engine.connect() as connection:
            self.assertNotEqual(connection.execute(self.service.profiles.select()).one().token, 'old')
        self.assertEqual(self.service.unlock_profile(self.profile['id'])['state'], 'ready')


class ForeignRequestTests(unittest.TestCase):
    def check(self, method, **headers):
        import app
        return app.foreign_request(SimpleNamespace(method=method, headers={k.replace('_', '-'): v for k, v in headers.items()}))

    def test_local_requests_pass(self):
        self.assertIsNone(self.check('GET', host='127.0.0.1:8001'))
        self.assertIsNone(self.check('POST', host='localhost:5173', origin='http://localhost:5173'))
        self.assertIsNone(self.check('POST', host='[::1]:8001', origin='http://[::1]:8001'))
        self.assertIsNone(self.check('DELETE', host='127.0.0.1:8001'))

    def test_other_hosts_and_sites_are_refused(self):
        self.assertIsNotNone(self.check('GET', host='attacker.example:8001'))  # DNS rebinding
        self.assertIsNotNone(self.check('POST', host='127.0.0.1:8001', origin='https://attacker.example'))
        self.assertIsNotNone(self.check('POST', host='127.0.0.1:8001', origin='null'))
        self.assertIsNotNone(self.check('POST', host='127.0.0.1:8001', sec_fetch_site='cross-site'))
        self.assertIsNotNone(self.check('POST', host='127.0.0.1.attacker.example'))


if __name__ == '__main__':
    unittest.main()
