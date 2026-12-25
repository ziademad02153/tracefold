"""Thorough depth for firmware: it goes on until nothing new is found and says what stayed open. The AI server is a stand-in."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from execution_core.contracts import SYSTEM_RULES, Policy, ProviderError, Snapshot
from providers import cpp_completion as completion
from providers import cpp_generation as gen
from providers.cpp_repository import CHostProvider
from requirements_store import linked_tests
from tests.test_cpp_provider import image_available
from tests.test_system_file_ai import FakeServer

PUMP = '''/* Drain pump of the washing machine. */
static int errors;
int pump_speed(int level)
{
    if (level > 80) {
        return 100;
    }
    if (level > 20) {
        return 50;
    }
    return 0;
}
int pump_error(int current)
{
    if (current >= 700) {
        errors++;
        return 1;
    }
    return 0;
}
'''
DOOR = '/* Door lock. */\nint door_locked(int speed) { return speed > 0; }\n'
HEAD = '#include "unity.h"\n#include "tf_fakes.h"\nint pump_speed(int level);\nint pump_error(int current);\nint door_locked(int speed);\n'
RULES = ({'id': 'REQ-1', 'text': 'The door stays locked while the drum turns.'}, {'id': 'REQ-2', 'text': 'The pump reports an error from 700 mA.'},
         {'id': 'REQ-3', 'text': 'The buzzer sounds for 3 seconds at the end.'})


def case(name, *checks, rule=''):
    above = f'/* RULE {rule} */\n' if rule else ''
    return f'{above}void {name}(void) {{ ' + ' '.join(f'TEST_ASSERT_EQUAL_INT({a}, {b});' for a, b in checks) + ' }\n'


def reply(*cases):
    code = HEAD + ''.join(cases) if cases else ''
    return json.dumps({'title': 'Tests', 'test_code': code, 'scenarios': [{'name': n, 'description': f'When {n} runs, the pump should follow its limits.'} for n in gen.test_names(code)]})


def asked(request):
    """What a request for more tests listed, or None for the first request about a file."""
    text = request['messages'][-1]['content']
    return json.loads(text[text.index('\n{') + 1:]) if text.startswith('Your tests above are kept') else None


class Project:
    def __init__(self, files):
        self.folder = tempfile.TemporaryDirectory()
        for name, source in files.items():
            (Path(self.folder.name) / name).write_text(source)
        self.snapshot = Snapshot('local/washer', 'local', Path(self.folder.name), 'c-' + Path(self.folder.name).name, 1)
        self.provider, self.policy = CHostProvider(), Policy(prepare_seconds=120, run_seconds=120)
        self.config = self.provider.validate(self.snapshot, self.provider.discover(self.snapshot, '.')['recommended_config'])
        self.environment = self.provider.prepare(self.snapshot, self.config, self.policy)

    def generate(self, selection, depth, rules=(), **more):
        token = SYSTEM_RULES.set(rules)
        try:
            return self.provider.generate_suite(self.snapshot, self.config, self.environment, {'selection': selection, 'depth': depth, **more}, 'abc123', self.policy)
        finally:
            SYSTEM_RULES.reset(token)


@unittest.skipUnless(image_available(), 'Docker image for C/C++ is not available')
class ThoroughTests(unittest.TestCase):
    def test_goes_on_until_nothing_new_is_found(self):
        rounds = []

        def answer(request):
            gaps = asked(request)
            if gaps is None:
                return reply(case('test_low', (0, 'pump_speed(10)')))
            rounds.append(gaps)
            if 'test_high' not in gaps['names_already_used']:
                return reply(case('test_high', (100, 'pump_speed(81)'), (50, 'pump_speed(80)'), (50, 'pump_speed(21)'), (0, 'pump_speed(20)')))
            if 'test_error' not in gaps['names_already_used']:
                return reply(case('test_error', (1, 'pump_error(700)')))
            return reply(case('test_low_again', (0, 'pump_speed(9)')))  # adds nothing

        project = Project({'pump.c': PUMP})
        with FakeServer(answer), patch.object(gen, 'boundaries', lambda *a, **k: []):
            saved = []
            draft = project.generate(['pump.c'], 'thorough', checkpoint=saved.append)
            names = [n for f in draft['files'] for n in gen.test_names(f['content'])]
            self.assertEqual(names, ['test_low', 'test_high', 'test_error'])  # the test that adds nothing is left out
            (left,) = draft['metadata']['untested']['modules']
            self.assertEqual((left['module'], left['lines'], [p['code'] for p in left['parts']]), ('pump.c', 1, ['return 0;']))
            self.assertEqual([m['code'] for m in left['mistakes']], ['errors++;'])  # nothing can show this counter
            self.assertEqual(left['changes'], len(left['mistakes']))
            self.assertIn('return 100;', json.dumps(rounds[0]['never_executed']))
            self.assertEqual([item['module'] for item in saved], ['pump.c'])

            # A quick result never stands in for a thorough one; a thorough one serves both.
            quick = project.generate(['pump.c'], 'quick')
            self.assertEqual((len(quick['files']), quick['metadata']['untested']['modules'][0]['changes']), (1, None))  # no mistakes were planted
            before = len(rounds)
            key = 'pump.c@' + saved[0]['sha']
            self.assertEqual(project.generate(['pump.c'], 'thorough', reuse={key: quick['metadata']['module_results'][0]})['metadata']['reused_modules'], 0)
            self.assertGreater(len(rounds), before)
            again = project.generate(['pump.c'], 'thorough', reuse={key: saved[0]})
            self.assertEqual((again['metadata']['reused_modules'], again['files']), (1, draft['files']))

    def test_every_rule_gets_its_own_request_and_a_rule_nobody_implements_is_named(self):
        def answer(request):
            fields = request['format']['properties']
            if 'items' in fields:
                return json.dumps({'items': [{'rule': 'REQ-1', 'file': 'door.c'}, {'rule': 'REQ-2', 'file': 'pump.c'}, {'rule': 'REQ-3', 'file': ''}]})
            gaps, module = asked(request), json.loads(request['messages'][1]['content'])['module']['path']
            if gaps is None:
                return reply(case('test_basic', (0, 'pump_speed(10)') if module == 'pump.c' else (0, 'door_locked(0)')))
            wanted = [r['id'] for r in gaps.get('rules', [])]
            if wanted == ['REQ-1']:
                return reply(case('test_locked', (1, 'door_locked(400)'), rule='REQ-1'))
            if wanted == ['REQ-2']:  # forgets to name the rule the first time
                return reply(case('test_error', (1, 'pump_error(700)'), rule='REQ-2' if 'An earlier answer' in request['messages'][-1]['content'] else ''))
            return reply()

        project = Project({'pump.c': PUMP, 'door.c': DOOR})
        with FakeServer(answer), patch.object(gen, 'boundaries', lambda *a, **k: []):
            draft = project.generate(['pump.c', 'door.c'], 'thorough', RULES)
        meta = draft['metadata']
        self.assertEqual(meta['system_file']['covered'], {'REQ-1': ['test_locked'], 'REQ-2': ['test_error']})
        self.assertEqual([(r['id'], r['reason']) for r in meta['untested']['rules']], [('REQ-3', completion.NO_FILE)])
        # Both files began with a test_basic; every name in a draft is now different and keeps its own sentence.
        names = [s['name'] for s in meta['scenarios']]
        self.assertEqual(len(names), len(set(names)))
        self.assertIn('test_basic_door', names)


    def test_a_check_that_was_cut_short_goes_on_and_saved_tests_do_not_block_the_next_one(self):
        online = [False]

        def answer(request):
            gaps = asked(request)
            if gaps is None:
                return reply(case('test_low', (0, 'pump_speed(10)')))
            if not online[0]:
                raise SystemExit  # the connection closes without an answer
            return reply(case('test_high', (100, 'pump_speed(81)'), (50, 'pump_speed(21)'))) if 'test_high' not in gaps['names_already_used'] else reply()

        project, saved = Project({'pump.c': PUMP}), []
        with FakeServer(answer), patch.object(gen, 'boundaries', lambda *a, **k: []), patch('providers.python_quality.sleep', lambda s: None):
            with patch.object(completion.model_settings, 'reachable', lambda: online[0]):
                first = project.generate(['pump.c'], 'thorough', checkpoint=saved.append)
                self.assertTrue(first['metadata']['untested']['modules'][0]['stopped'])
                online[0] = True
                key = 'pump.c@' + saved[0]['sha']
                second = project.generate(['pump.c'], 'thorough', reuse={key: saved[0]}, checkpoint=saved.append)
            self.assertEqual(second['files'][0], first['files'][0])  # the finished part stays as it is
            self.assertEqual([n for f in second['files'] for n in gen.test_names(f['content'])], ['test_low', 'test_high'])
            self.assertFalse(second['metadata']['untested']['modules'][0]['stopped'])

            # "Save tests into my project" writes these files next to the code. Checking again and running them still works.
            root = Path(project.folder.name)
            (root / 'tracefold_tests').mkdir()
            for f in second['files']:
                (root / f['path']).write_text(f['content'], newline='\r\n')
            suite = {**second, 'id': 'abc123'}
            run = project.provider.execute_suite(project.snapshot, project.config, project.environment, suite, project.policy)
            self.assertEqual({t['status'] for t in run['tests']}, {'passed'})
            again = project.generate(['pump.c'], 'thorough', reuse={key: saved[-1]})
            self.assertEqual((again['metadata']['reused_modules'], again['files']), (1, second['files']))
            (root / second['files'][1]['path']).write_text('/* changed by hand */')
            token = SYSTEM_RULES.set(())
            other = project.provider.generate_suite(project.snapshot, project.config, project.environment,
                                                    {'selection': ['pump.c'], 'depth': 'thorough', 'reuse': {key: saved[-1]}}, 'def456', project.policy)
            SYSTEM_RULES.reset(token)
            self.assertEqual([f['content'] for f in other['files']], [f['content'] for f in second['files']])
            self.assertTrue(other['files'][1]['path'].endswith('_def456.c'))
            project.provider.execute_suite(project.snapshot, project.config, project.environment, suite, project.policy)

            # Removing a test in the review opens its gaps again.
            path = second['files'][1]['path']
            reviewed = project.provider.review_suite(project.snapshot, project.config, project.environment, suite, [path + '::test_high'], {}, project.policy)
            (now,), (before,) = reviewed['metadata']['untested']['modules'], second['metadata']['untested']['modules']
            self.assertGreater(now['lines'], before['lines'])
            edited = project.provider.edited_metadata(suite, suite['files'][:1])
            self.assertIn('changed after this was measured', edited['untested']['modules'][0]['note'])

    def test_mistakes_are_not_called_noticed_when_no_test_passes(self):
        project = Project({'door.c': DOOR})
        files = [{'path': 'tracefold_tests/test_door_a.c', 'content': '/* tracefold-module: door.c */\n' + HEAD + case('test_wrong', (0, 'door_locked(5)'))}]
        gaps = project.provider._gaps(project.snapshot, project.config, project.environment, files, 'door.c', 'abc123', project.policy, {})
        self.assertEqual((gaps['lines'], gaps['changes']), ([], None))
        self.assertIn('no test passes', completion.untested({'id': 'door.c', 'source': DOOR}, gaps)['note'])


class ReadingTests(unittest.TestCase):
    CODE = ('/* tracefold-module: heat.c */\n#include "unity.h"\n\n/* RULE REQ-1 */\nvoid test_a(void) { TEST_ASSERT_EQUAL(0, f(90)); }\n\n'
            '/* RULE REQ-2 */\n// second line\nvoid test_b(void) { TEST_ASSERT_EQUAL(1, f(10)); }\n')

    def test_removing_a_test_takes_its_rule_along(self):
        self.assertEqual(linked_tests(gen.remove_tests(self.CODE, {'test_a'}), ['REQ-1', 'REQ-2']), {'REQ-2': ['test_b']})
        self.assertEqual(linked_tests(gen.remove_tests(self.CODE, {'test_b'}), ['REQ-1', 'REQ-2']), {'REQ-1': ['test_a']})
        first = '/* tracefold-module: heat.c */\nvoid test_a(void) { TEST_ASSERT(1); }\n'
        self.assertIn('tracefold-module: heat.c', gen.remove_tests(first, {'test_a'}))

    def test_an_empty_line_below_the_rule_changes_nothing(self):
        spaced = self.CODE.replace('REQ-1 */\n', 'REQ-1 */\n\n')
        self.assertEqual(linked_tests(gen.remove_tests(spaced, {'test_a'}), ['REQ-1', 'REQ-2']), {'REQ-2': ['test_b']})
        self.assertIn('int x; // speed', gen.remove_tests('int x; // speed\nvoid test_a(void) { TEST_ASSERT(1); }\n', {'test_a'}))

    def test_a_note_that_a_rule_is_not_tested_is_no_test(self):
        ids = ['REQ-1', 'REQ-2', 'REQ-3']
        self.assertEqual(linked_tests(self.CODE + '/* REQ-3: the buzzer is in another file */\n', ids), {'REQ-1': ['test_a'], 'REQ-2': ['test_b']})
        self.assertEqual(linked_tests(self.CODE.replace('// second line', '// REQ-3: not implemented in this file'), ids), {'REQ-1': ['test_a'], 'REQ-2': ['test_b']})
        self.assertEqual(linked_tests('def test_a():\n    # REQ-1\n    assert f(\n1)\n\n# REQ-2 is about another file\nLIMIT = 3\n', ids), {'REQ-1': ['test_a']})

    def test_words_in_comments_are_no_process_calls(self):
        self.assertFalse(gen.outside_calls('/* the system (heater, motor) stops */ x = 1; // fork(\nputs("exec(");'))
        self.assertTrue(gen.outside_calls('system("dir");'))

    def test_a_new_name_is_free_in_its_own_file_too(self):
        code = 'void test_start(void) { TEST_ASSERT(1); }\nvoid test_start_door(void) { TEST_ASSERT(1); }\n'
        result = {'module': 'door.c', 'files': [{'path': 't.c', 'content': code}], 'scenarios': [], 'checks': []}
        gen.rename_tests(result, {'test_start'})
        self.assertEqual(gen.test_names(result['files'][0]['content']), ['test_start_door_2', 'test_start_door'])

    def test_putting_a_test_back_brings_its_rule_along(self):
        without = gen.remove_tests(self.CODE, {'test_a'})
        self.assertEqual(linked_tests(gen.restore_tests(without, self.CODE, ['test_a']), ['REQ-1', 'REQ-2']), {'REQ-1': ['test_a'], 'REQ-2': ['test_b']})

    def test_names_repeated_in_another_file_are_told_apart(self):
        code = 'TEST(Motor, Init) { EXPECT_EQ(1, 1); }\nTEST(Motor, Stop) { EXPECT_EQ(1, 1); }\n'
        result = {'module': 'src/motor.cpp', 'files': [{'path': 't.cpp', 'content': code}], 'scenarios': [{'name': 'Motor.Init', 'description': 'x'}],
                  'checks': [{'path': 't.cpp', 'preview': {'Motor.Init': {'status': 'passed'}}}]}
        gen.rename_tests(result, {'Motor.Init'})
        self.assertEqual(gen.test_names(result['files'][0]['content']), ['Motor.Init_motor', 'Motor.Stop'])
        self.assertEqual((result['scenarios'][0]['name'], list(result['checks'][0]['preview'])), ('Motor.Init_motor', ['Motor.Init_motor']))


class RuleTests(unittest.TestCase):
    """Why a rule has no test, with the AI replaced by fixed answers."""

    def reasons(self, rules, places, write, files=('pump.c', 'door.c', 'fan.c')):
        modules = {m: {'id': m, 'source': '', 'symbols': [], 'cxx': False} for m in files}
        results = [{'module': m, 'files': [{'path': m, 'content': f'void test_{m[:-2]}(void) {{ }}\n'}], 'scenarios': [], 'checks': []} for m in files[:2]]
        asks = []

        def owner(schema, messages, seconds):
            asks.append(json.loads(messages[1]['content']))
            return completion.Owners(items=[{'rule': r['id'].lower(), 'file': places[r['id']]} for r in asks[-1]['rules'] if r['id'] in places])

        def extra(context, module, messages, existing, instruction, path, purpose, wanted):
            code = write(module['id'], wanted)
            return code if not code else ({'path': path, 'content': code}, [], {'preview': {}})

        token = SYSTEM_RULES.set(tuple({'id': i, 'text': 'x'} for i in rules))
        try:
            with patch('providers.python_quality.model_call', owner), patch.object(completion, 'extra_tests', extra), patch.object(completion, 'conversation', lambda *a: []):
                return completion.complete_rules({}, modules, results, 'abcdef0'), results, asks
        finally:
            SYSTEM_RULES.reset(token)

    def test_the_reason_says_what_was_really_found(self):
        found, _, asks = self.reasons(['R-1', 'R-2', 'R-3', 'R-4', 'R-5'], {'R-1': '', 'R-2': 'src/fan.c', 'R-3': 'unknown.c', 'R-4': 'pump.c'}, lambda module, wanted: None)
        self.assertEqual(found, {'R-1': completion.NO_FILE, 'R-2': completion.OTHER_FILE.format('fan.c'), 'R-3': completion.NO_OWNER,
                                 'R-4': completion.NOTHING_IN_FILE.format('pump.c'), 'R-5': completion.NO_OWNER})
        self.assertEqual([len(a['rules']) for a in asks], [5, 2])  # only the rules without a usable answer are asked about again

    def test_a_rule_tested_along_the_way_is_not_open(self):
        rules = [f'R-{i}' for i in range(1, 10)]
        found, results, _ = self.reasons(rules, dict.fromkeys(rules, 'pump.c'), lambda module, wanted: ''.join(f'/* RULE {r} */\nvoid test_{r[2:]}(void) {{ }}\n' for r in rules))
        self.assertEqual((found, len(results[0]['files'])), ({}, 2))

    def test_a_test_for_a_rule_is_kept_although_its_name_exists(self):
        plan = gen.MorePlan(title='t', scenarios=[], test_code='/* RULE R-1 */\nvoid test_old(void) { TEST_ASSERT(1); }\nvoid test_other(void) { TEST_ASSERT(1); }\n')
        context = dict.fromkeys(('snapshot', 'config', 'policy', 'trial', 'tracer'))
        with patch.object(gen, '_request_plan', lambda *a: (plan, 1)), patch.object(gen, 'validate_proposal', lambda *a: None), \
                patch.object(gen, 'self_check', lambda s, c, path, module, code, *a: (code, {'preview': {}})):
            module = {'id': 'pump.c', 'cxx': False}
            more = gen.extra_tests(context, module, [], ['test_old', 'test_other'], '', 'p.c', 'x', ['R-1'])
            self.assertEqual(gen.test_names(more[0]['content']), ['test_old_rule'])
            self.assertIs(gen.extra_tests(context, module, [], ['test_old', 'test_other'], '', 'p.c', 'x'), False)


class StoppingTests(unittest.TestCase):
    """The search itself, with the builds replaced by a table of what each test closes."""

    def run_search(self, lines, closes, reachable=True):
        module = {'id': 'pump.c', 'source': '\n'.join(f'line{i};' for i in range(1, 400)), 'symbols': [], 'cxx': False}
        result, asked_for = {'files': [{'path': 'main', 'content': ''}], 'scenarios': [], 'checks': []}, []

        def probe(files, module_id, state):
            gone = {n for f in files for n in closes.get(f['path'], ())}
            return {'lines': [n for n in lines if n not in gone], 'changes': []}

        def extra(context, module, messages, existing, instruction, path, purpose):
            asked_for.append(path)
            if not closes:
                raise ProviderError('The company model could not be reached.')
            return ({'path': path, 'content': ''}, [], {'preview': {}}) if path in closes else None

        with patch.object(completion, 'extra_tests', extra), patch.object(completion, 'conversation', lambda *a: []), \
                patch.object(completion.model_settings, 'reachable', lambda: reachable):
            return completion.complete_module({'probe': probe}, module, result, 'abcdef0'), result, asked_for

    def path(self, number):
        return f'tracefold_tests/test_pump_more{number}_abcdef.c'

    def test_a_sweep_that_closes_nothing_is_the_last(self):
        lines = [10 * i for i in range(1, 21)]  # 20 separate places: three requests in a sweep
        gaps, result, asked_for = self.run_search(lines, {self.path(2): lines[8:16], self.path(4): lines[:2]})
        self.assertEqual(len(gaps['lines']), 10)
        self.assertEqual([f['path'] for f in result['files']], ['main', self.path(2), self.path(4)])
        self.assertEqual(len(asked_for), 3 + 2 + 2)  # each sweep asks about every open place; the last one brought nothing

    def test_a_server_that_is_gone_keeps_what_is_done(self):
        gaps, result, asked_for = self.run_search([10, 20], {}, reachable=False)
        self.assertEqual((gaps['stopped'], gaps['lines'], len(asked_for)), (True, [10, 20], 1))

    def test_a_failed_request_costs_only_itself(self):
        gaps, _, asked_for = self.run_search([10 * i for i in range(1, 21)], {})
        self.assertEqual((gaps.get('stopped'), len(asked_for)), (None, 3))


if __name__ == '__main__':
    unittest.main()
