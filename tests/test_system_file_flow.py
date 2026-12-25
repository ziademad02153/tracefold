"""The whole cycle with real builds: system file, accepted rule, tests written by a stand-in AI, a code that breaks the rule."""
import json
import tempfile
import unittest
from pathlib import Path

from execution_core.contracts import SYSTEM_RULES, Policy, Snapshot
from providers.cpp_repository import CHostProvider
from tests.test_cpp_provider import image_available
from tests.test_system_file_ai import FakeServer, store, upload

RULE = 'السخان لازم يفصل عند 90 درجة'
TEST = ('#include "unity.h"\n#include "tf_fakes.h"\nint heater_on(int t);\n/* RULE REQ-1 */\nvoid test_off_at_90(void) { TEST_ASSERT_EQUAL(0, heater_on(90)); }\n'
        '/* RULE REQ-1 */\nvoid test_on_below(void) { TEST_ASSERT_EQUAL(1, heater_on(90 - 1)); }\n')


@unittest.skipUnless(image_available(), 'Docker image for C/C++ is not available')
class CycleTests(unittest.TestCase):
    def test_the_system_file_wins_over_the_code(self):
        def answer(request):
            fields = request['format']['properties']
            if 'test_code' in fields:
                return json.dumps({'title': 'Heater', 'test_code': TEST, 'scenarios': [{'name': n, 'description': 'When the water is hot, the heater should follow the rule.'} for n in ('test_off_at_90', 'test_on_below')]})
            # The judge is wrong on purpose: it wants the test to follow the code.
            wrong = {'test': 'test_off_at_90', 'test_expects': 'off at 90', 'code_does': 'on below 95', 'requirement': 'none', 'verdict': 'wrong_expectation', 'confidence': 'high',
                     'explanation': 'The code uses 95.', 'conclusion': 'The test is wrong.'}
            allowed = set(next(iter(request['format']['$defs'].values()))['properties'])
            return json.dumps({'items': [{k: v for k, v in wrong.items() if k in allowed}]})

        documents = store()
        document = upload(documents, 'system.txt', f'REQ-1 {RULE}'.encode())
        with tempfile.TemporaryDirectory() as folder, FakeServer(answer):
            (Path(folder) / 'heat.c').write_text('int heater_on(int t) { return t < 95; }\n')
            snapshot, provider, policy = Snapshot('local/oven', 'local', Path(folder), 'c-' + Path(folder).name, 1), CHostProvider(), Policy(prepare_seconds=120, run_seconds=120)
            self.assertEqual(documents.accepted('local/oven'), ())  # nothing counts before a person accepts it
            import requirements_store as rs
            documents.review(document['id'], rs.Review(token=document['token'], rules=[{**document['rules'][0], 'status': 'accepted'}]))
            token = SYSTEM_RULES.set(documents.accepted('local/oven'))
            try:
                config = provider.validate(snapshot, provider.discover(snapshot, '.')['recommended_config'])
                environment = provider.prepare(snapshot, config, policy)
                draft = provider.generate_suite(snapshot, config, environment, {'selection': ['heat.c'], 'depth': 'quick'}, 'cycle1', policy)
            finally:
                SYSTEM_RULES.reset(token)
            suite = {'id': 'cycle1', **draft}
            run = provider.execute_suite(snapshot, config, environment, suite, policy)

            class Service:
                def list(self, repo):
                    return [{'runs': [{'completed_at': '2026', 'tests': run['tests']}]}]

                def list_suites(self, repo):
                    return [{**suite, 'state': 'approved'}]

            trace = documents.trace('local/oven', Service())
        self.assertEqual({t['id'].split('::')[1]: t['status'] for t in run['tests']}, {'test_off_at_90': 'failed', 'test_on_below': 'passed'})
        (rule,) = trace['rules']
        self.assertEqual((rule['id'], rule['text'], rule['state']), ('REQ-1', RULE, 'failing'))
        self.assertIn('Expected 0 Was 1', next(t['detail'] for t in rule['tests'] if t['test'] == 'test_off_at_90'))


if __name__ == '__main__':
    unittest.main()
