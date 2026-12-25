"""One command that says whether everything Tracefold needs is ready: npm run check

Looks at Docker, the build images, the ports, the AI server, each model it uses, and finally writes and runs a real test for a
six-line firmware file. Changes nothing in any project. Add --quick to skip the models and the trial.
"""
import base64
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from time import monotonic
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import model_settings  # noqa: E402
from runtime_paths import runtime_directory  # noqa: E402

HEATER = '''/* Water heater. The heater must switch off when the water reaches 90 degrees. */
int heater_on(int celsius)
{
    return celsius < 90;
}
'''


def docker(*args, seconds=30):
    try:
        return subprocess.run(['docker', *args], capture_output=True, text=True, timeout=seconds, encoding='utf-8', errors='replace')
    except (OSError, subprocess.TimeoutExpired):
        return None


def check_docker():
    if not shutil.which('docker'):
        return False, 'Docker Desktop is not installed.', 'Install Docker Desktop. The tests run inside it.'
    answer = docker('info', '--format', '{{.OSType}}')
    if not answer or answer.returncode:
        return False, 'Docker is not running.', 'Open Docker Desktop, wait until it says it is running, then run this again.'
    if answer.stdout.strip() != 'linux':
        return False, 'Docker uses Windows containers.', 'Right-click the Docker icon and choose "Switch to Linux containers".'
    return True, 'Docker is running.', ''


def check_image(image, folder, purpose):
    answer = docker('image', 'inspect', image)
    if answer and not answer.returncode:
        return True, f'{purpose} are installed.', ''
    return False, f'{purpose} are missing.', f'With internet, run once in the Tracefold folder: docker build -t {image} {folder}'


def call(path, payload=None, seconds=120):
    request = Request(model_settings.base_url() + path, data=json.dumps(payload).encode() if payload else None, headers={'Content-Type': 'application/json'})
    with build_opener(ProxyHandler({})).open(request, timeout=seconds) as response:
        return json.loads(response.read(5_000_000))


def check_server():
    if not model_settings.reachable(5):
        return False, f'The AI server at {model_settings.base_url()} does not answer.', \
            'Connect to the company network. If you are connected, ask the person responsible for the server whether it is on and its address is right (OLLAMA_BASE_URL).'
    try:
        names = [m['name'] for m in call('/api/tags', seconds=15).get('models', [])]
    except (URLError, OSError, ValueError, KeyError) as error:
        return False, f'The AI server answers, but not as expected ({str(error)[:120]}).', 'Ask the person responsible for the server.'
    return True, f'The AI server answers and has {len(names)} model(s).', ''


def check_model(role, purpose):
    name = model_settings.model(role)
    names = [m['name'] for m in call('/api/tags', seconds=15).get('models', [])]
    if name not in names:
        return False, f'The model that {purpose} is missing: {name}', \
            f'Ask for it to be installed (ollama pull {name}), or choose another one in Tracefold on the project page. Installed: {", ".join(names[:12]) or "none"}'
    start = monotonic()
    answer = call('/api/chat', {'model': name, 'stream': False, 'think': False, 'keep_alive': '10m', 'options': {'temperature': 0, 'num_ctx': 32768, 'num_predict': 60},
                                'format': {'type': 'object', 'properties': {'ready': {'type': 'boolean'}}, 'required': ['ready']},
                                'messages': [{'role': 'user', 'content': 'Return {"ready": true}.'}]}, 300)
    json.loads(answer['message']['content'])
    seconds = monotonic() - start
    where = next((m for m in call('/api/ps', seconds=15).get('models', []) if m.get('name') == name), {})
    slow = where.get('size') and where.get('size_vram', 0) < 0.95 * where['size']
    note = ' It does not fit on the graphics card completely, so writing tests will be slow.' if slow else ''
    return True, f'The model that {purpose} answers: {name} ({seconds:.0f} s).{note}', ''


def check_pictures():
    from system_file_ai import ocr_model, read_picture
    name = ocr_model()
    if not name:
        return None, 'No model that reads pictures is installed.', \
            'Only needed when the system file has scanned pages or pictures. Ask for deepseek-ocr, or write those rules by hand.'
    from PIL import Image, ImageDraw
    picture = Image.new('RGB', (900, 160), 'white')
    ImageDraw.Draw(picture).text((30, 50), 'The heater switches off at 90 degrees', fill='black', font_size=40)
    out = io.BytesIO(); picture.save(out, 'PNG')
    text = ' '.join(read_picture(name, base64.b64encode(out.getvalue()).decode()))
    if '90' not in text:
        return False, f'The model that reads pictures ({name}) did not read a simple picture.', 'Try another one: set TRACEFOLD_OCR_MODEL, or write rules shown in pictures by hand.'
    return True, f'The model that reads pictures works: {name}', ''


def check_ports():
    import socket
    busy = []
    for port in (8001, 3000, 5173):
        with socket.socket() as probe:
            probe.settimeout(1)
            if probe.connect_ex(('127.0.0.1', port)) == 0:
                try:
                    with build_opener(ProxyHandler({})).open(f'http://127.0.0.1:{port}' + ('/openapi.json' if port == 8001 else '/'), timeout=3) as response:
                        ours = b'Tracefold' in response.read(200_000)
                except (URLError, OSError, ValueError):
                    ours = False
                if not ours:
                    busy.append(port)
    if 8001 in busy or {3000, 5173} <= set(busy):  # the page moves to 5173 when 3000 is taken
        return False, 'Another program uses port ' + ' and '.join(map(str, busy)) + ', which Tracefold needs.', 'Close that program before npm start.'
    return True, 'Nothing blocks the Tracefold page.', ''


def check_whole_cycle():
    """A real test, written by the real AI and run in Docker, for a file whose right behaviour is known."""
    from execution_core.contracts import SYSTEM_RULES, Policy, Snapshot
    from providers.cpp_repository import CHostProvider
    start = monotonic()
    with tempfile.TemporaryDirectory() as folder:
        (Path(folder) / 'heater.c').write_text(HEATER, encoding='utf-8')
        provider, policy = CHostProvider(), Policy()
        snapshot = Snapshot('local/readiness', 'local', Path(folder), 'ready-' + Path(folder).name, 1)
        token = SYSTEM_RULES.set(({'id': 'REQ-1', 'text': 'The heater switches off when the water reaches 90 degrees.'},))
        try:
            config = provider.validate(snapshot, provider.discover(snapshot, '.')['recommended_config'])
            environment = provider.prepare(snapshot, config, policy)
            draft = provider.generate_suite(snapshot, config, environment, {'selection': ['heater.c'], 'depth': 'quick'}, 'ready1', policy)
        finally:
            SYSTEM_RULES.reset(token)
    results = [p['status'] for c in draft['metadata']['self_check'] for p in c['preview'].values()]
    passed, seconds = results.count('passed'), monotonic() - start
    if not passed:
        return False, f'The AI wrote {len(results)} test(s) for a tiny example and none passed.', 'Try another model for writing tests on the project page.'
    named = draft['metadata']['system_file'].get('covered')
    note = '' if named else ' It did not name the rule it was given, so check the rules on the results page with care.'
    return True, f'The AI wrote {len(results)} test(s) for a tiny example, {passed} passed ({seconds:.0f} s).{note}', ''


def main():
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    model_settings.configure(runtime_directory(ROOT, os.getenv('TRACEFOLD_DATA_DIR')))
    quick, problems = '--quick' in sys.argv, 0

    def show(check, *args):
        nonlocal problems
        try:
            ok, text, todo = check(*args)
        except Exception as error:  # a readiness check reports, it never crashes
            ok, text, todo = False, f'{check.__name__.replace("check_", "").replace("_", " ").capitalize()} could not be checked: {str(error)[:300]}', 'Send this line to the person responsible for Tracefold.'
        print(('OK      ' if ok else 'NOTE    ' if ok is None else 'PROBLEM ') + text, flush=True)
        if todo:
            print('        What to do: ' + todo, flush=True)
        problems += ok is False
        return ok

    print('Checking what Tracefold needs. This takes a few minutes the first time.\n', flush=True)
    ready = show(check_docker)
    if ready:
        ready = show(check_image, 'tracefold-cpp:3', 'runner/cpp', 'The firmware test tools')
        show(check_image, 'tracefold-board:1', 'runner/board', 'The virtual board tools')
    show(check_ports)
    server = show(check_server)
    if server and not quick:
        models = [show(check_model, 'test_model', 'writes tests'), show(check_model, 'triage_model', 'explains failures')]
        show(check_pictures)
        if ready and all(models):
            show(check_whole_cycle)
    if not problems and quick:
        print('\nThe basics are ready. Run it without --quick to try the AI as well.')
    elif not problems:
        print('\nEverything is ready. Start with: npm start')
    else:
        print(f'\n{problems} problem(s). Fix them from the top, then run this again.')
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
