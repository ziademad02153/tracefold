"""Company model selection shared by generation and review.

Resolution order for each role: saved workspace setting, environment variable, default.
Defaults come from a measured comparison on the company server (see docs/validation).
"""
import json
import os
from pathlib import Path
from threading import Lock
from urllib.request import ProxyHandler, Request, build_opener

# A different model judges failures than the one that wrote the tests (measured: see docs/validation).
DEFAULTS = {'test_model': 'qwen3-coder:30b', 'review_model': 'qwen3-coder:30b', 'triage_model': 'qwen3.5:35b-a3b'}
ENVIRONMENT = {'test_model': 'TRACEFOLD_TEST_MODEL', 'review_model': 'TRACEFOLD_REVIEW_MODEL', 'triage_model': 'TRACEFOLD_TRIAGE_MODEL'}
_settings_file = None
_lock = Lock()


def configure(data_root):
    global _settings_file
    _settings_file = Path(data_root) / 'model_settings.json'


def base_url():
    return os.getenv('OLLAMA_BASE_URL', 'http://10.11.3.181:11434').rstrip('/')


def _saved():
    if _settings_file and _settings_file.is_file():
        try:
            return json.loads(_settings_file.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
    return {}


def model(role):
    return _saved().get(role) or os.getenv(ENVIRONMENT[role]) or DEFAULTS[role]


def reachable(timeout=3):
    """Whether the model server accepts connections, checked in a few seconds. Optional AI steps are skipped when it does
    not, instead of waiting for a long request to time out."""
    import socket
    from urllib.parse import urlsplit
    address = urlsplit(base_url())
    try:
        with socket.create_connection((address.hostname, address.port or (443 if address.scheme == 'https' else 80)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def available(timeout=8):
    with build_opener(ProxyHandler({})).open(Request(base_url() + '/api/tags'), timeout=timeout) as response:
        data = json.loads(response.read(2_000_000))
    return sorted(({'name': item['name'], 'parameters': item.get('details', {}).get('parameter_size'),
                    'family': item.get('details', {}).get('family')} for item in data.get('models', [])),
                  key=lambda item: item['name'])


def save(values):
    if not _settings_file:
        raise RuntimeError('Model settings are not configured.')
    with _lock:
        current = _saved()
        current.update({key: value for key, value in values.items() if key in DEFAULTS and value})
        _settings_file.write_text(json.dumps(current, indent=2), encoding='utf-8')
    return {role: model(role) for role in DEFAULTS}
