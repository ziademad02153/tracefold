"""npm run check: what it says when things are ready, missing or broken. The AI server is a stand-in."""
import contextlib
import io
import json
import sys
import unittest
from unittest.mock import patch

from scripts import check_ready
from tests.test_cpp_provider import image_available
from tests.test_system_file_ai import FakeServer

TEST = ('#include "unity.h"\n#include "tf_fakes.h"\nint heater_on(int celsius);\n/* RULE REQ-1 */\nvoid test_off(void) { TEST_ASSERT_EQUAL_INT(0, heater_on(90)); }\n'
        '/* RULE REQ-1 */\nvoid test_on(void) { TEST_ASSERT_EQUAL_INT(1, heater_on(89)); }\n')


def answer(request):
    if 'images' in request['messages'][0]:
        return 'The heater switches off at 90 degrees'
    if 'ready' in request['format']['properties']:
        return '{"ready": true}'
    return json.dumps({'title': 'Heater', 'test_code': TEST, 'scenarios': [{'name': n, 'description': 'The heater follows the limit.'} for n in ('test_off', 'test_on')]})


class ReadinessTests(unittest.TestCase):
    def run_check(self, *arguments, **patches):
        out = io.StringIO()
        out.reconfigure = lambda **k: None
        with patch.object(sys, 'argv', ['check_ready.py', *arguments]), patch.multiple(check_ready, **patches), contextlib.redirect_stdout(out):
            return check_ready.main(), out.getvalue()

    def test_a_missing_model_is_named_with_what_to_do(self):
        with FakeServer(answer), patch.dict('os.environ', {'TRACEFOLD_TRIAGE_MODEL': 'judge:1'}):
            code, text = self.run_check(check_ports=lambda: (True, 'ports', ''), check_docker=lambda: (False, 'Docker is not running.', 'Open Docker Desktop.'))
        self.assertEqual(code, 1)
        self.assertIn('OK      The model that writes tests answers: qwen3-coder:30b', text)
        self.assertIn('PROBLEM The model that explains failures is missing: judge:1', text)
        self.assertIn('ollama pull judge:1', text)
        self.assertIn('OK      The model that reads pictures works: deepseek-ocr:3b', text)
        self.assertIn('2 problem(s)', text)

    def test_a_check_that_breaks_is_reported(self):
        def broken():
            raise RuntimeError('odd')
        broken.__name__ = 'check_ports'
        code, text = self.run_check('--quick', check_ports=broken, check_docker=lambda: (False, 'x', ''), check_server=lambda: (False, 'y', ''))
        self.assertEqual(code, 1)
        self.assertIn('PROBLEM Ports could not be checked: odd', text)

    @unittest.skipUnless(image_available(), 'Docker image for C/C++ is not available')
    def test_the_whole_cycle(self):
        with FakeServer(answer):
            ok, text, _ = check_ready.check_whole_cycle()
        self.assertTrue(ok, text)
        self.assertIn('2 passed', text)
        self.assertNotIn('did not name the rule', text)


if __name__ == '__main__':
    unittest.main()
