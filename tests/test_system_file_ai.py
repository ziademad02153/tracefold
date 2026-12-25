"""The system file as the expected behaviour, tried end to end against a stand-in for the company AI server."""
import base64
import io
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

import requirements_store as rs
import system_file_ai as ai
from execution_core.contracts import SYSTEM_RULES, Policy, Snapshot
from providers import cpp_generation as gen
from pathlib import Path
import tempfile

RULE = 'The heater switches off at 90 degrees.'


class FakeServer:
    """Answers /api/tags and /api/chat the way Ollama does and keeps every request."""

    def __init__(self, answer):
        seen = self.requests = []

        class Handler(BaseHTTPRequestHandler):
            def send(self, value):
                body = json.dumps(value).encode()
                self.send_response(200); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)

            def do_GET(self):
                self.send({'models': [{'name': 'qwen3-coder:30b', 'details': {}}, {'name': 'deepseek-ocr:3b', 'details': {}}]})

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                seen.append(request)
                self.send({'done': True, 'done_reason': 'stop', 'message': {'content': answer(request)}})

            def log_message(self, *args):
                pass

        self.http = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.http.server_port}'

    def __enter__(self):
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.patch = patch.dict('os.environ', {'OLLAMA_BASE_URL': self.url}); self.patch.start()
        return self

    def __exit__(self, *args):
        self.patch.stop(); self.http.shutdown(); self.http.server_close()


def store():
    return rs.RequirementStore(create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool))


def scanned_pdf():
    from PIL import Image
    import random
    picture = Image.new('RGB', (600, 400)); random.seed(1)
    picture.putdata([(random.randrange(256),) * 3 for _ in range(600 * 400)])
    out = io.BytesIO(); picture.save(out, 'PDF'); return out.getvalue()


def upload(target, name, data):
    return target.upload(rs.Upload(repo='local/oven', name=name, content_base64=base64.b64encode(data).decode()))


class SystemFileTests(unittest.TestCase):
    def test_contents_pages_and_page_headers_are_not_rules(self):
        pages = [['ACME oven spec 1', 'REQ-1 Heater limit ........ 3', 'Page 1'], ['ACME oven spec 2', 'text', 'Page 2'], ['ACME oven spec 3', 'REQ-1 The heater shall stop at 90 C.', 'Page 3']]
        furniture, shape = rs._page_furniture(pages)
        kept = [{'location': 'page', 'text': l} for p in pages for l in p if shape(l) not in furniture and not rs.CONTENTS.search(l)]
        self.assertEqual([(r['id'], r['text']) for r in rs.find_rules(kept)], [('REQ-1', 'The heater shall stop at 90 C.')])

    def test_ai_reads_pictures_and_only_quoted_rules_are_kept(self):
        def answer(request):
            if 'images' in request['messages'][0]:
                return 'Door sensor\nWhen the door opens the motor stops within 2 seconds.\n'
            return json.dumps({'rules': [{'quote': 'When the door opens the motor stops within 2 seconds.', 'text': 'When the door opens the motor stops within 2 seconds.'},
                                         {'quote': 'When the door opens the motor stops within 2 seconds.', 'text': 'The motor stops within 5 seconds.'},
                                         {'quote': 'The lamp must blink forever.', 'text': 'The lamp must blink.'}]})
        with FakeServer(answer) as server:
            target = store()
            document = upload(target, 'scan.pdf', scanned_pdf())
            self.assertEqual((document['picture_count'], document['rules'], 'pictures' in document), (1, [], False))
            read = target.read_with_ai(document['id'])
            self.assertEqual(server.requests[0]['model'], 'deepseek-ocr:3b')
        self.assertEqual([(r['text'], r['status'], r['origin']) for r in read['rules']], [('When the door opens the motor stops within 2 seconds.', 'proposed', 'model')])
        self.assertIn('read by AI', read['rules'][0]['location'])
        self.assertEqual((read['ai'], read['pictures_read']), ({'at': read['ai']['at'], 'added': 1, 'refused': 2}, True))

    def test_without_the_server_nothing_is_lost(self):
        target = store()
        document = upload(target, 'spec.txt', b'REQ-1 The heater shall stop at 90 C.')
        with patch('model_settings.reachable', return_value=False), self.assertRaises(HTTPException) as failure:
            target.read_with_ai(document['id'])
        self.assertEqual(failure.exception.status_code, 503)
        self.assertEqual(len(target.get(document['id'])['rules']), 1)

    def test_arabic_rules_keep_their_numbers(self):
        rules, refused = ai.propose([{'location': 'page 1', 'text': 'السخان بيفصل عند ٩٠ درجة'}],
                                    lambda *a, **k: ai.FoundRules(rules=[ai.Found(quote='السخان بيفصل عند ٩٠ درجة', text='السخان يفصل عند 90 درجة')]))
        self.assertEqual((len(rules), refused), (1, 0))

    def test_accepted_rules_are_the_expected_behaviour_when_tests_are_written(self):
        code = ('#include "unity.h"\n#include "tf_fakes.h"\nint heater_on(int t);\n/* RULE REQ-1 */\nvoid test_limit(void) { TEST_ASSERT_EQUAL(0, heater_on(90)); }\n'
                '/* RULE REQ-2 */\nvoid test_fan(void) { TEST_ASSERT_EQUAL(1, heater_on(20)); }\n')
        plan = json.dumps({'title': 'Heater', 'test_code': code, 'scenarios': [{'name': 'test_limit', 'description': 'When it is hot, the heater should stop.'}, {'name': 'test_fan', 'description': 'When it is cold, it should heat.'}]})
        rules = ({'id': 'REQ-1', 'text': RULE}, {'id': 'REQ-2', 'text': 'The fan runs for 30 seconds.'}, {'id': 'REQ-3', 'text': 'The lamp blinks.'})
        with tempfile.TemporaryDirectory() as folder, FakeServer(lambda request: plan) as server:
            (Path(folder) / 'heat.c').write_text('int heater_on(int t) { return t < 95; }\n')
            token = SYSTEM_RULES.set(rules)
            try:
                result = gen.generate(Snapshot('local/x', 'local', Path(folder), 'h', 1), {'component_root': '.', 'family': 'stm8'}, {}, {'selection': ['heat.c'], 'depth': 'quick'}, 'k1', Policy())
            finally:
                SYSTEM_RULES.reset(token)
            sent = server.requests[0]['messages']
        self.assertIn('stand above the code', sent[0]['content'])
        self.assertEqual(json.loads(sent[1]['content'])['system_rules'][0], {'id': 'REQ-1', 'text': RULE})
        described = {s['name']: s['description'] for s in result['metadata']['scenarios']}
        self.assertTrue(described['test_limit'].startswith('[REQ-1]'))
        self.assertNotIn('CHECK', described['test_limit'])
        self.assertIn('CHECK: the rule says 30', described['test_fan'])
        self.assertEqual(result['metadata']['system_file']['without_test'], ['REQ-3'])

    def test_a_brace_on_its_own_line_is_still_a_test(self):
        self.assertEqual(gen.test_names('#include "unity.h"\nvoid test_a(void);\nvoid test_a(void)\n{\n}\n'), ['test_a'])
        self.assertEqual(gen.test_names('#include <gtest/gtest.h>\nTEST(Heater, Stops)\n{\n}\n'), ['Heater.Stops'])

    def test_python_and_projects_without_rules_are_unchanged(self):
        self.assertEqual(SYSTEM_RULES.get(), ())
        self.assertEqual(gen.system_rules('int x;'), [])


if __name__ == '__main__':
    unittest.main()
