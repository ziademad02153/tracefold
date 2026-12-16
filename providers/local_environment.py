"""Isolated host environments for running project tests without Docker.

Each distinct (interpreter, dependency set, project source) gets its own virtual
environment under the application data folder. Project dependencies are never
installed into Tracefold's own interpreter, and test processes receive a
minimal environment without the operator's credentials.

This is dependency isolation, not a security sandbox: project code still runs
with the operator's user permissions. Docker remains the isolated mode.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

from execution_core.contracts import ProviderError, identity

COVERAGE_PLUGIN = 'pytest-cov>=5,<8'
# Variables a test process needs to start on Windows/Linux; everything else
# (tokens, cloud keys, proxies with credentials) is withheld.
PASS_THROUGH = ('SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATHEXT', 'TEMP', 'TMP', 'TMPDIR', 'HOME', 'USERPROFILE',
                'LOCALAPPDATA', 'APPDATA', 'LANG', 'LC_ALL', 'NUMBER_OF_PROCESSORS', 'PROCESSOR_ARCHITECTURE', 'OS')
INSTALL_PASS_THROUGH = ('HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY', 'http_proxy', 'https_proxy', 'no_proxy',
                        'PIP_INDEX_URL', 'PIP_EXTRA_INDEX_URL', 'PIP_TRUSTED_HOST', 'PIP_CERT', 'SSL_CERT_FILE')


def default_root():
    configured = os.getenv('TRACEFOLD_ENVIRONMENTS_DIR')
    return Path(configured) if configured else Path(tempfile.gettempdir()) / 'tracefold-environments'


def scripts_dir(venv):
    return venv / ('Scripts' if os.name == 'nt' else 'bin')


def venv_python(venv):
    return scripts_dir(venv) / ('python.exe' if os.name == 'nt' else 'python')


def find_interpreter(runtime):
    """Return an interpreter for the requested X.Y runtime, or explain what exists."""
    host = f'{sys.version_info.major}.{sys.version_info.minor}'
    if runtime == host:
        return sys.executable
    candidates = [['py', f'-{runtime}']] if os.name == 'nt' else [[f'python{runtime}']]
    for prefix in candidates:
        try:
            probe = subprocess.run([*prefix, '-c', 'import sys;print(sys.executable)'],
                                   capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=20)
        except (OSError, subprocess.SubprocessError):
            continue
        if probe.returncode == 0 and probe.stdout.strip():
            return probe.stdout.strip().splitlines()[-1]
    raise ProviderError(f'Python {runtime} is not installed on this host (available: {host}). '
                        f'Install Python {runtime}, choose runtime {host}, or use the Docker execution mode.')


def test_environment(venv, extra=None):
    env = {key: os.environ[key] for key in PASS_THROUGH if key in os.environ}
    env['PATH'] = os.pathsep.join([str(scripts_dir(venv)), os.environ.get('SYSTEMROOT', '') + '\\System32' if os.name == 'nt' else '/usr/bin:/bin'])
    env.update({'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONIOENCODING': 'utf-8', 'PYTHONNOUSERSITE': '1',
                'QT_QPA_PLATFORM': 'offscreen', 'MPLBACKEND': 'Agg', 'VIRTUAL_ENV': str(venv)})
    env.update(extra or {})
    return env


def _install_environment(venv):
    env = test_environment(venv)
    env.update({key: os.environ[key] for key in INSTALL_PASS_THROUGH if key in os.environ})
    # Snapshots carry no .git directory; VCS-versioned builds (setuptools-scm, hatch-vcs) need a stand-in version.
    env.setdefault('SETUPTOOLS_SCM_PRETEND_VERSION', '0.0.0')
    return env


def prepare(snapshot, config, policy, root):
    interpreter = find_interpreter(config['runtime'])
    requirements = sorted(set(config.get('resolved_inputs', [])) | {COVERAGE_PLUGIN})
    component = (snapshot.path / config['component_root']).resolve()
    key = identity({'format': 2, 'runtime': config['runtime'], 'interpreter': interpreter, 'requirements': requirements,
                    'project': snapshot.content_hash if config.get('install_project') else None,
                    'component': config['component_root'] if config.get('install_project') else None})[:16]
    root = Path(root)
    venv = root / key
    marker = venv / 'tracefold-environment.json'
    if marker.is_file() and usable(venv):
        manifest = json.loads(marker.read_text(encoding='utf-8'))
        return _ready(snapshot, config, venv, manifest, 'Reused isolated environment ' + key + '.')
    if venv.exists():
        # Damaged (files removed by cleanup tools or antivirus, or an interrupted build): rebuild instead of failing.
        shutil.rmtree(venv, ignore_errors=True)
    root.mkdir(parents=True, exist_ok=True)
    staging = root / ('.b' + uuid4().hex[:6])  # short: Windows paths inside site-packages get long
    log = []
    try:
        created = subprocess.run([interpreter, '-m', 'venv', str(staging)], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120)
        log.append(created.stdout + created.stderr)
        if created.returncode:
            raise ProviderError('Could not create an isolated Python environment.\n' + '\n'.join(log)[-4000:])
        python = venv_python(staging)
        install = [str(python), '-m', 'pip', 'install', '--disable-pip-version-check', '--no-input', *requirements]
        with tempfile.TemporaryDirectory(prefix='tf-src-', ignore_cleanup_errors=True) as build_root:
            if config.get('install_project'):
                # Builds write metadata/build folders into the source tree; never let them touch the verified snapshot.
                build_copy = Path(build_root) / 'src'
                shutil.copytree(component, build_copy)
                install.append(str(build_copy))
            done = subprocess.run(install, capture_output=True, text=True, encoding='utf-8', errors='replace', env=_install_environment(staging),
                                  timeout=max(30, policy.prepare_seconds - 30))
        log.append(done.stdout[-20000:] + done.stderr[-20000:])
        if done.returncode:
            raise ProviderError('Dependency installation failed; the environment was not marked ready.\n' + done.stderr[-6000:])
        listed = subprocess.run([str(python), '-m', 'pip', 'list', '--format=json', '--disable-pip-version-check'],
                                capture_output=True, text=True, encoding='utf-8', errors='replace', env=test_environment(staging), timeout=60)
        packages = json.loads(listed.stdout) if listed.returncode == 0 else []
        version = subprocess.run([str(python), '-c', 'import sys;print(sys.version.split()[0])'],
                                 capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=20).stdout.strip()
        generated = build_generated_files(python, component, config) if config.get('install_project') else []
        plugins = subprocess.run([str(python), '-c', 'import importlib.metadata as m,json;print(json.dumps(sorted({e.name for e in m.entry_points(group="pytest11")})))'],
                                 capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30)
        pytest_plugins = [p for p in (json.loads(plugins.stdout) if plugins.returncode == 0 else []) if p not in ('pytest_cov', 'cov')]
        manifest = {'suite_execution_version': 1, 'executor_sha256': identity(Path(__file__).with_name('repository_executor.py').read_text(encoding='utf-8')),
                    'python_version': version, 'python': version, 'interpreter': interpreter,
                    'packages': sorted(f"{p['name']}=={p['version']}" for p in packages), 'requested': requirements,
                    'build_generated_files': generated, 'pytest_plugins': pytest_plugins}
        (staging / 'tracefold-environment.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
        for attempt in range(8):
            try:
                staging.rename(venv)
                break
            except OSError:
                if marker.is_file():  # another preparation finished first
                    break
                if attempt == 7:
                    raise
                # On Windows a virus scanner or the search indexer briefly holds files that were just written.
                time.sleep(0.25 * (attempt + 1))
        return _ready(snapshot, config, venv, manifest, '\n'.join(log)[-30000:])
    except subprocess.TimeoutExpired as failure:
        raise ProviderError('Environment preparation exceeded its time limit.') from failure
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def build_generated_files(python, component, config):
    """Python files the build created inside the project's packages (e.g. _version.py from setuptools-scm/hatch-vcs).

    Tests import the snapshot's source first; without these files such imports fail even though the installed
    copy works. They are re-created in each temporary source copy, never written to the snapshot."""
    probe = subprocess.run([str(python), '-c', 'import sysconfig;print(sysconfig.get_paths()["purelib"])'],
                           capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=20)
    if probe.returncode:
        return []
    site = Path(probe.stdout.strip())
    found = []
    for base in [component / p for p in config.get('pythonpath') or ['.']]:
        if not base.is_dir():
            continue
        for package in [d for d in base.iterdir() if d.is_dir() and (d / '__init__.py').is_file()]:
            installed = site / package.name
            if not installed.is_dir():
                continue
            for file in installed.rglob('*.py'):
                relative = file.relative_to(installed)
                if not (package / relative).exists() and file.stat().st_size <= 100000:
                    found.append({'path': (package / relative).relative_to(component).as_posix(),
                                  'content': file.read_text(encoding='utf-8', errors='replace')})
    return found[:20]


def _ready(snapshot, config, venv, manifest, log):
    return {'status': 'ready', 'id': 'local-' + venv.name, 'target': 'local-python', 'base_image': manifest.get('interpreter'),
            'venv': str(venv), 'source_hash': snapshot.content_hash, 'profile_inputs_hash': identity(config),
            'manifest': manifest, 'log': log,
            'dependency_mode': 'Isolated per-project virtual environment on this host (dependency isolation, not a security sandbox)'}


def usable(venv):
    """The interpreter exists and actually starts."""
    python = venv_python(Path(venv))
    if not python.is_file():
        return False
    try:
        return subprocess.run([str(python), '-c', 'import pytest'], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def check(snapshot, config, environment):
    venv = Path(environment.get('venv', ''))
    if (environment.get('source_hash') != snapshot.content_hash or environment.get('profile_inputs_hash') != identity(config)):
        raise ProviderError('Prepared environment does not match this source/configuration. Prepare it again.')
    if not venv_python(venv).is_file() or not (venv / 'tracefold-environment.json').is_file():
        raise ProviderError('The isolated environment for this profile no longer exists. Prepare it again.')
    return venv
