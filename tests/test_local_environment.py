"""Host virtualenv mode: dependencies stay out of Tracefold's interpreter and secrets stay out of tests."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from execution_core.contracts import Policy, ProviderError, Snapshot
from providers import local_environment
from providers.python_repository import PythonRepositoryProvider


def pip_index_reachable():
    probe = subprocess.run([sys.executable, '-m', 'pip', 'download', '--no-deps', '--only-binary=:all:', '-d',
                            tempfile.gettempdir(), '--disable-pip-version-check', 'iniconfig==2.0.0'],
                           capture_output=True, timeout=60)
    return probe.returncode == 0


class LocalEnvironmentUnitTests(unittest.TestCase):
    def test_test_environment_withholds_credentials(self):
        with patch.dict(os.environ, {'GITHUB_TOKEN': 'secret', 'AWS_SECRET_ACCESS_KEY': 'x', 'TEMP': 'C:/t'}):
            env = local_environment.test_environment(Path('venv'))
        self.assertNotIn('GITHUB_TOKEN', env)
        self.assertNotIn('AWS_SECRET_ACCESS_KEY', env)
        self.assertEqual(env['QT_QPA_PLATFORM'], 'offscreen')
        self.assertTrue(env['PATH'].startswith(str(local_environment.scripts_dir(Path('venv')))))

    def test_missing_runtime_is_reported_not_silently_substituted(self):
        with patch('subprocess.run', side_effect=OSError()):
            with self.assertRaises(ProviderError) as failure:
                local_environment.find_interpreter('3.7')
        self.assertIn('not installed', str(failure.exception))

    def test_stale_environment_is_rejected(self):
        snapshot = Snapshot('local/x', 'r', Path('.'), 'hash', 1)
        with self.assertRaises(ProviderError):
            local_environment.check(snapshot, {'a': 1}, {'source_hash': 'other', 'profile_inputs_hash': 'x', 'venv': 'missing'})


@unittest.skipUnless(os.getenv('TRACEFOLD_NETWORK_TESTS') == '1' or pip_index_reachable(), 'Package index unreachable')
class LocalEnvironmentIntegrationTests(unittest.TestCase):
    def test_prepare_installs_into_isolated_venv_and_runs_baseline(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'source'
            source.mkdir()
            (source / 'calc.py').write_text('def add(a, b):\n    return a + b\n')
            (source / 'test_calc.py').write_text('import iniconfig\nfrom calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n')
            snapshot = Snapshot('local/calc', 'local', source, 'h1', 2)
            provider = PythonRepositoryProvider(environments_dir=root / 'envs', mode='local')
            host = f'{sys.version_info.major}.{sys.version_info.minor}'
            config = provider.validate(snapshot, {'runtime': host, 'install_project': False, 'pythonpath': ['.'],
                                                  'packages': ['pytest==8.3.5', 'iniconfig==2.0.0']})
            environment = provider.prepare(snapshot, config, Policy())
            self.assertEqual(environment['target'], 'local-python')
            venv = Path(environment['venv'])
            self.assertTrue(venv.is_relative_to(root / 'envs'))
            self.assertIn('iniconfig==2.0.0', environment['manifest']['packages'])
            result = provider.execute(snapshot, config, environment, Policy())
            self.assertEqual([t['status'] for t in result['tests']], ['passed'])
            again = provider.prepare(snapshot, config, Policy())
            self.assertEqual(again['id'], environment['id'])
            self.assertIn('Reused', again['log'])


if __name__ == '__main__':
    unittest.main()
