"""Self-check of drafts, review edits, failure triage plumbing and background jobs."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine

from execution_core.contracts import Policy, ProviderError, Snapshot, report
from execution_core.jobs import JobManager
from providers import python_quality
from providers.python_generation import review
from providers.python_quality import remove_tests, self_check, test_side_failure

CODE = '''from app.calc import add


def test_add_small():
    assert add(1, 2) == 3


@pytest_mark_placeholder
def test_add_broken():
    assert add(1) == 1


def test_add_wrong_expectation():
    assert add(2, 2) == 5
'''.replace('@pytest_mark_placeholder\n', '')


class ClassificationTests(unittest.TestCase):
    def test_crash_in_test_file_is_broken_but_assertion_is_a_disagreement(self):
        path = 'tests/test_tracefold_calc_ab12.py'
        self.assertTrue(test_side_failure('failed', 'E TypeError: add() missing 1 required positional argument\n\ntests/test_tracefold_calc_ab12.py:9: TypeError', path))
        self.assertFalse(test_side_failure('failed', 'E assert 4 == 5\n\ntests/test_tracefold_calc_ab12.py:13: AssertionError', path))
        self.assertFalse(test_side_failure('failed', 'E Failed: DID NOT RAISE <class ValueError>\n\ntests/test_tracefold_calc_ab12.py:13: Failed', path))
        self.assertFalse(test_side_failure('failed', 'E RuntimeError: door open\n\napp/calc.py:4: RuntimeError', path))
        self.assertTrue(test_side_failure('error', 'fixture not found', path))

    def test_remove_tests_keeps_the_rest_of_the_file(self):
        result = remove_tests(CODE, {'test_add_broken'})
        self.assertNotIn('test_add_broken', result)
        self.assertIn('def test_add_small', result)
        self.assertIn('def test_add_wrong_expectation', result)
        compile(result, 'x', 'exec')


class SelfCheckTests(unittest.TestCase):
    path = 'tests/test_tracefold_calc_ab12.py'

    def outcome(self, code):
        results = {'test_add_small': {'status': 'passed', 'detail': ''}}
        if 'def test_add_broken' in code:
            results['test_add_broken'] = {'status': 'failed', 'detail': f'E TypeError: missing argument\n\n{self.path}:9: TypeError'}
        if 'def test_add_fixed' in code:
            results['test_add_fixed'] = {'status': 'passed', 'detail': ''}
        results['test_add_wrong_expectation'] = {'status': 'failed', 'detail': f'E assert 4 == 5\n\n{self.path}:13: AssertionError'}
        return {'results': results, 'collection_error': None}

    def test_broken_tests_are_repaired_and_disagreements_are_explained(self):
        repaired_code = CODE.replace('def test_add_broken():\n    assert add(1) == 1', 'def test_add_fixed():\n    assert add(1, 0) == 1')
        verdict = {'items': [{'test': 'test_add_wrong_expectation', 'path': self.path, 'verdict': 'wrong_expectation',
                              'confidence': 'high', 'explanation': '2 + 2 is 4; the test expected 5.'}]}
        with patch.object(python_quality, 'triage', return_value=verdict) as triage:
            code, record = self_check(self.path, CODE, lambda files: self.outcome(files[0]['content']),
                                      lambda current, broken: repaired_code, {}, Policy())
        self.assertIn('test_add_fixed', code)
        self.assertEqual(record['rounds'], 1)
        self.assertEqual(record['repaired'], ['test_add_broken'])
        self.assertEqual(record['dropped'], [])
        self.assertEqual(record['preview']['test_add_wrong_expectation']['verdict'], 'wrong_expectation')
        self.assertEqual(triage.call_count, 1)

    def test_unrepairable_tests_are_dropped_not_shipped(self):
        with patch.object(python_quality, 'model_call', side_effect=ValueError('invalid model output')):
            code, record = self_check(self.path, CODE, lambda files: self.outcome(files[0]['content']),
                                      lambda current, broken: current, {}, Policy())
        self.assertNotIn('test_add_broken', code)
        self.assertEqual([item['test'] for item in record['dropped']], ['test_add_broken'])
        self.assertEqual(record['preview']['test_add_wrong_expectation']['verdict'], 'unclear')

    def test_file_that_never_loads_is_rejected(self):
        with self.assertRaises(ProviderError):
            self_check(self.path, CODE, lambda files: {'results': {}, 'collection_error': 'ImportError: no module app'},
                       lambda current, broken: current, {}, Policy())


class ReviewTests(unittest.TestCase):
    def test_rejected_tests_are_removed_and_unknown_ids_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'app').mkdir()
            (root / 'app/calc.py').write_text('def add(a, b):\n    return a + b\n')
            snapshot = Snapshot('local/calc', 'local', root, 'h', 1)
            path = 'test_tracefold_calc_ab12.py'
            suite = {'id': 's', 'files': [{'path': path, 'content': CODE}],
                     'metadata': {'scenarios': [{'name': 'test_add_small', 'description': 'When adding 1 and 2, add should return 3.'}]}}
            result = review(snapshot, {'component_root': '.'}, {}, suite, [path + '::test_add_broken'], {}, Policy())
            self.assertNotIn('test_add_broken', result['files'][0]['content'])
            self.assertEqual(result['metadata']['review']['kept'], 2)
            self.assertEqual(result['metadata']['scenarios'][0]['description'], 'When adding 1 and 2, add should return 3.')
            with self.assertRaises(ProviderError):
                review(snapshot, {'component_root': '.'}, {}, suite, [path + '::test_missing'], {}, Policy())


class JobTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.engine = create_engine('sqlite:///' + str(Path(self.temp.name) / 'jobs.db'))

    def tearDown(self):
        self.engine.dispose(); self.temp.cleanup()

    def test_progress_result_and_failures_are_persisted(self):
        jobs = JobManager(self.engine, synchronous=True)
        def work():
            report('generate', 'Writing tests for a.py', 1, 3)
            return {'ok': True}
        job = jobs.submit('pipeline', 'p1', 'local/x', work, 'Generating')
        self.assertEqual(job['state'], 'succeeded')
        self.assertEqual(job['result'], {'ok': True})
        failed = jobs.submit('pipeline', 'p1', 'local/x', lambda: (_ for _ in ()).throw(ProviderError('model unreachable')), 'Generating')
        self.assertEqual((failed['state'], failed['error']), ('failed', 'model unreachable'))
        crashed = jobs.submit('triage', 'r1', 'local/x', lambda: 1 / 0, 'Explaining')
        self.assertEqual(crashed['state'], 'failed')
        self.assertNotIn('ZeroDivision', crashed['error'])

    def test_restart_marks_unfinished_jobs_interrupted(self):
        jobs = JobManager(self.engine, synchronous=True)
        with self.engine.begin() as connection:
            connection.execute(jobs.jobs.insert().values(id='j', kind='pipeline', subject='p', repo='local/x', state='running',
                                                         payload={'label': 'x', 'created_at': '2026-01-01'}))
        restarted = JobManager(self.engine, synchronous=True)
        self.assertEqual(restarted.get('j')['state'], 'interrupted')
        self.assertEqual(restarted.list('local/x'), [])


if __name__ == '__main__':
    unittest.main()


class StepTraceTests(unittest.TestCase):
    def test_trace_records_real_return_values_over_misleading_comments(self):
        from providers.step_trace import as_text, trace
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'test_heater_trace.py'
            path.write_text(
                'class Heater:\n'
                '    def __init__(self):\n        self.on = False\n'
                '    def update(self, temp):\n        self.on = temp < 98\n        return self.on\n\n'
                'def test_band():\n'
                '    h = Heater()\n'
                '    h.update(98)  # turns the heater on\n'
                '    assert h.on is True\n')
            text = as_text(trace(str(path), 'test_heater_trace', 'test_band'))
        self.assertIn('`h.update(98)  # turns the heater on` returned False', text)
        self.assertIn('outcome: AssertionError', text)


class MutationTests(unittest.TestCase):
    def test_mutants_target_executed_lines_and_apply_cleanly(self):
        from providers.python_mutation import apply, mutants
        source = ('def band(temp, target):\n'
                  '    if temp < target - 2:\n'
                  '        return True\n'
                  '    return temp >= target + 2 and not False\n'
                  'def unused(x):\n'
                  '    return x * 3\n')
        found = mutants(source, executed_lines={2, 3, 4})
        changes = {(m['line'], m['what']) for m in found}
        self.assertIn((2, '`<` changed to `<=`'), changes)
        self.assertIn((2, '`-` changed to `+`'), changes)
        self.assertIn((3, '`True` changed to `False`'), changes)
        self.assertNotIn(6, {m['line'] for m in found})  # never executed, reported as missing instead
        for mutant in found:
            compile(apply(source, mutant), 'm', 'exec')
        lowered = apply(source, next(m for m in found if m['what'] == '`<` changed to `<=`'))
        self.assertIn('if temp <= target - 2:', lowered)


class SpecCorrectionTests(unittest.TestCase):
    path = 'tests/test_tracefold_calc_ab12.py'
    code = 'from app.calc import add\n\ndef test_add_small():\n    assert add(1, 2) == 3\n\ndef test_add_rule():\n    assert add(2, 2) == 5\n'

    def run_check(self, corrected):
        def trial(files):
            text = files[0]['content']
            rule = 'passed' if '== 4' in text else 'failed'
            small = 'passed' if 'add(1, 2) == 3' in text else 'failed'
            return {'results': {'test_add_small': {'status': small, 'detail': ''},
                                'test_add_rule': {'status': rule, 'detail': f'E assert 4 == 5\n\n{self.path}:7: AssertionError'}},
                    'collection_error': None}
        verdict = {'items': [{'test': 'test_add_rule', 'path': self.path, 'verdict': 'wrong_expectation', 'confidence': 'high',
                              'requirement': 'add returns the arithmetic sum.', 'explanation': '2 + 2 is 4.'}]}
        with patch.object(python_quality, 'triage', return_value=verdict):
            return self_check(self.path, self.code, trial, lambda c, b: c, {}, Policy(), correct=lambda c, items: corrected)

    def test_documented_rule_correction_is_applied_and_disclosed(self):
        code, record = self.run_check(self.code.replace('== 5', '== 4'))
        self.assertIn('== 4', code)
        self.assertEqual(record['corrected_to_spec'][0]['test'], 'test_add_rule')
        self.assertEqual(record['preview']['test_add_rule']['status'], 'passed')

    def test_correction_that_changes_other_tests_is_rejected(self):
        code, record = self.run_check(self.code.replace('== 5', '== 4').replace('add(1, 2) == 3', 'add(1, 2) == 9'))
        self.assertIn('== 5', code)
        self.assertEqual(record['corrected_to_spec'], [])


class FinalizeTests(unittest.TestCase):
    def test_tests_that_check_nothing_are_dropped_not_fatal(self):
        from providers.python_quality import finalize
        code = 'def test_ok():\n    assert 1 + 1 == 2\n\ndef test_nothing():\n    x = 1\n'
        record = {'dropped': [], 'preview': {'test_ok': {'status': 'passed'}, 'test_nothing': {'status': 'passed'}}}
        result = finalize('tests/test_x.py', code, record)
        self.assertNotIn('test_nothing', result)
        self.assertEqual(record['dropped'][0]['test'], 'test_nothing')
        self.assertNotIn('test_nothing', record['preview'])
        with self.assertRaises(ProviderError):
            finalize('tests/test_x.py', 'def test_nothing():\n    pass\n', None)


class IsolationTests(unittest.TestCase):
    def test_test_that_passes_alone_is_treated_as_order_dependent(self):
        from providers.python_quality import order_dependent
        outcome = {'results': {'test_a': {'status': 'passed', 'detail': ''},
                               'test_b': {'status': 'failed', 'detail': 'E assert 7 == 5\n\nt.py:3: AssertionError'},
                               'test_c': {'status': 'failed', 'detail': 'E assert 1 == 2\n\nt.py:5: AssertionError'}}}
        def trial(files, select=None):
            name = select[0].split('::')[1]
            return {'results': {name: {'status': 'passed' if name == 'test_b' else 'failed', 'detail': ''}}}
        found = order_dependent('t.py', 'code', outcome, trial)
        self.assertEqual(list(found), ['test_b'])  # test_c also fails alone: a genuine disagreement, left for the judge
        self.assertIn('ORDER-DEPENDENT', found['test_b'])


class SuiteCheckTests(unittest.TestCase):
    def test_leaking_test_in_another_file_is_found_and_removed(self):
        from providers.python_quality import suite_check
        a = {'path': 'test_a.py', 'content': 'def test_activate():\n    assert True\n\ndef test_clean():\n    assert True\n'}
        b = {'path': 'test_b.py', 'content': 'def test_number():\n    assert True\n'}
        records = [{'path': 'test_a.py', 'preview': {'test_activate': {'status': 'passed'}, 'test_clean': {'status': 'passed'}}, 'dropped': []},
                   {'path': 'test_b.py', 'preview': {'test_number': {'status': 'passed'}}, 'dropped': []}]
        def trial(files, select=None):
            ran = select or [f['path'] for f in files]
            leak = any(x in ('test_a.py', 'test_a.py::test_activate') for x in ran) and 'def test_activate' in files[0]['content']
            results = {'test_activate': {'status': 'passed'}, 'test_clean': {'status': 'passed'},
                       'test_number': {'status': 'failed' if leak else 'passed'}}
            return {'results': results, 'collection_error': None}
        files, result = suite_check([a, b], records, trial)
        self.assertEqual([r['test'] for r in result['removed_leaky_tests']], ['test_activate'])
        self.assertNotIn('test_activate', files[0]['content'])
        self.assertEqual(result['still_interfering'], [])


class CrashNoteTests(unittest.TestCase):
    def test_native_crash_points_at_project_hardware_code(self):
        from providers.python_quality import crash_note
        detail = ('Windows fatal exception: access violation\n\nCurrent thread (most recent call first):\n'
                  '  File "C:\\x\\site-packages\\nidaqmx\\task.py", line 90 in __init__\n'
                  '  File "E:\\p\\main.py", line 1028 in _connect_daq\n'
                  '  File "E:\\p\\main.py", line 415 in __init__\n'
                  '  File "E:\\Tracefold\\providers\\repository_executor.py", line 166 in <module>\n')
        note = crash_note(detail)
        self.assertIn('_connect_daq (main.py:1028)', note)
        self.assertNotIn('nidaqmx', note.split('inside')[1].split('.')[0])
        self.assertIsNone(crash_note('E assert 1 == 2'))


class CommonModeTests(unittest.TestCase):
    def test_identical_product_errors_across_tests_are_a_setup_defect(self):
        from providers.python_quality import common_mode
        err = 'E ValueError: not enough values to unpack (expected 2, got 0)\n\nmain.py:415: ValueError'
        outcome = {'results': {f't{i}': {'status': 'failed', 'detail': err} for i in range(4)}}
        outcome['results']['t9'] = {'status': 'failed', 'detail': 'E assert 1 == 2\n\nt.py:3: AssertionError'}
        found = common_mode(outcome)
        self.assertEqual(sorted(found), ['t0', 't1', 't2', 't3'])
        self.assertEqual(common_mode({'results': {'a': {'status': 'failed', 'detail': err}}}), {})


class RepairFailureTests(unittest.TestCase):
    def test_failed_repair_keeps_working_tests(self):
        path = 'tests/test_tracefold_calc_ab12.py'
        def trial(files, select=None):
            code = files[0]['content']
            results = {'test_add_small': {'status': 'passed', 'detail': ''}}
            if 'def test_add_broken' in code:
                results['test_add_broken'] = {'status': 'failed', 'detail': f'E TypeError: x\n\n{path}:9: TypeError'}
            results['test_add_wrong_expectation'] = {'status': 'passed', 'detail': ''}
            return {'results': results, 'collection_error': None}
        def failing_repair(code, broken):
            raise ProviderError('model returned an empty file')
        code, record = self_check(path, CODE, trial, failing_repair, {}, Policy())
        self.assertIn('def test_add_small', code)
        self.assertNotIn('def test_add_broken', code)
        self.assertEqual([d['test'] for d in record['dropped']], ['test_add_broken'])


class CrashIsolationTests(unittest.TestCase):
    def test_tests_that_crash_the_process_are_isolated_and_removed(self):
        path = 'tests/test_tracefold_gui_ab12.py'
        code = 'def test_window():\n    assert open_window()\n\ndef test_label():\n    assert 1 == 1\n'
        crash = 'Windows fatal exception: access violation\n  File "E:\\p\\main.py", line 1028 in _connect_daq\n'
        def trial(files, select=None):
            text = files[0]['content']
            runs_window = 'def test_window' in text and (select is None or select[0].endswith('::test_window'))
            if runs_window:
                return {'results': {}, 'collection_error': crash}
            names = [select[0].split('::')[1]] if select else ['test_label']
            return {'results': {n: {'status': 'passed', 'detail': ''} for n in names}, 'collection_error': None}
        result, record = self_check(path, code, trial, lambda c, b: c, {}, Policy())
        self.assertNotIn('def test_window', result)
        self.assertIn('def test_label', result)
        self.assertIn('crashes the test process', record['dropped'][0]['reason'])


class CancelJobTests(unittest.TestCase):
    def test_cancel_stops_at_next_progress_report(self):
        from sqlalchemy import create_engine
        with tempfile.TemporaryDirectory() as temporary:
            engine = create_engine('sqlite:///' + str(Path(temporary) / 'j.db'))
            jobs = JobManager(engine, synchronous=True)
            def work():
                job_id = jobs.list('local/x')[0]['id']
                jobs.cancel(job_id)
                report('generate', 'next module', 2, 5)
                return {'should': 'not reach'}
            job = jobs.submit('pipeline', 'p', 'local/x', work, 'Generating')
            self.assertEqual(job['state'], 'cancelled')
            self.assertIn('Stopped at your request', job['error'])
            engine.dispose()
