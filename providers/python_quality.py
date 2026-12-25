"""Quality steps around generated tests: trial execution, repair of broken tests,
plain-language failure triage and engineer review edits.

Separation of concerns: a *broken* test crashes in its own code (wrong import,
wrong call signature, bad mock) and says nothing about the product, so it is
repaired or removed automatically. A *disagreeing* test runs correctly but its
expectation differs from what the code does; only a person can decide which side
is wrong, so it is kept, explained, and left for review.
"""
import ast
import json
from pathlib import PurePosixPath
import re
from time import monotonic, sleep
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

from pydantic import BaseModel, ConfigDict, Field

import model_settings
from execution_core.contracts import ProviderError, report

MAX_REPAIR_ROUNDS = 2
LOCATION = re.compile(r'^([^\s:][^:\n]*?\.py):(\d+): ([A-Za-z_][\w.]*)', re.M)
ASSERTION_LIKE = {'AssertionError', 'Failed'}  # 'Failed' covers pytest.raises "DID NOT RAISE"


def context_size(messages, num_predict):
    """The server silently cuts a prompt longer than its window, so a large firmware file gets a larger window."""
    need = sum(len(m['content']) for m in messages) // 3 + num_predict
    return next((size for size in (32768, 65536) if need <= size), 131072)


def model_call(schema, messages, seconds, num_predict=8192, role='test_model', think=False):
    """One structured call to the company model; raises ProviderError on transport failure."""
    payload = {'model': model_settings.model(role), 'stream': False, 'think': think, 'format': schema.model_json_schema(),
               'options': {'temperature': 0, 'num_ctx': context_size(messages, num_predict), 'num_predict': num_predict}, 'keep_alive': '5m', 'messages': messages}
    request = Request(model_settings.base_url() + '/api/chat', data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json'})
    last = None
    for attempt in range(3):
        try:
            with build_opener(ProxyHandler({})).open(request, timeout=max(10, seconds)) as response:
                raw = response.read(600001)
            break
        except TimeoutError as failure:
            raise ProviderError(f'The AI took longer than {int(max(10, seconds))} s to answer. The file may be too large for one '
                                'request; select fewer modules or a faster model, then retry.') from failure
        except (URLError, OSError) as failure:  # the shared server occasionally resets connections
            if isinstance(getattr(failure, 'reason', None), TimeoutError):
                raise ProviderError(f'The AI took longer than {int(max(10, seconds))} s to answer. The file may be too large for one '
                                    'request; select fewer modules or a faster model, then retry.') from failure
            last = failure
            if attempt < 2:
                report('model', f'The AI server did not answer; trying again in {(3, 12)[attempt]} seconds…')
                sleep((3, 12)[attempt])
    else:
        raise ProviderError('The company model could not be reached. Saved work is unchanged; retry shortly.') from last
    if len(raw) > 600000:
        raise ValueError('Model response exceeded the size limit.')
    data = json.loads(raw)
    if not data.get('done') or data.get('done_reason') == 'length':
        raise ValueError('Model response was truncated.')
    return schema.model_validate_json(data['message']['content'])


def _escaped(text):
    """Look-alike characters (Greek mu vs micro sign, Cyrillic vs Latin) are invisible to a reader; show code points."""
    return text.encode('ascii', 'backslashreplace').decode() if any(ord(c) > 127 for c in text) else 'same as diagnostic (ASCII only)'


CRASH_MARKERS = ('Windows fatal exception', 'Fatal Python error', 'Segmentation fault', 'access violation')
FRAME = re.compile(r'File "([^"]+)", line (\d+) in (\S+)')


def crash_note(detail):
    """Explain a native crash in terms of the project's own code, so a repair knows what to fake."""
    if not any(marker in (detail or '') for marker in CRASH_MARKERS):
        return None
    frames = [(f, l, fn) for f, l, fn in FRAME.findall(detail)
              if 'site-packages' not in f and 'repository_executor' not in f and 'step_trace' not in f and not f.startswith('<')]
    where = ' <- '.join(f'{fn} ({PurePosixPath(f.replace(chr(92), "/")).name}:{l})' for f, l, fn in frames[:6]) or 'unknown project code'
    return ('NATIVE CRASH: the whole test process crashed (not a Python exception) inside ' + where + '. This almost always means '
            'real hardware, driver or device code ran (no device exists here). In every test, patch the hardware-facing class '
            'or function named in that chain with unittest.mock.patch BEFORE creating objects that use it (for example patch '
            'the module\'s DAQ/serial/socket wrapper), and never call methods that open real devices.')


def failure_summary(detail):
    lines = [line.strip() for line in (detail or '').splitlines() if line.strip()]
    errors = [line[2:].strip() for line in lines if line.startswith('E ')]
    main = next((e for e in errors if e[:1] not in '+-?'), errors[-1] if errors else None)
    if main:
        return main[:300]
    return (lines[-1] if lines else 'No diagnostic was recorded.')[:300]


def test_side_failure(status, detail, test_path):
    """True when the test crashed in its own code rather than disagreeing with the product."""
    if status == 'error':
        return True
    if status != 'failed':
        return False
    found = LOCATION.findall(detail or '')
    if not found:
        return False
    file, _, exception = found[-1]
    if exception.split('.')[-1] in ASSERTION_LIKE:
        return False
    return PurePosixPath(file.replace('\\', '/')).name == PurePosixPath(test_path).name


def remove_tests(code, names):
    """Delete whole test functions (with decorators) by name, leaving the rest of the file untouched."""
    tree = ast.parse(code)
    lines = code.splitlines(keepends=True)
    spans = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names:
            start = min([node.lineno] + [d.lineno for d in node.decorator_list]) - 1
            spans.append((start, node.end_lineno))
    for start, end in sorted(spans, reverse=True):
        del lines[start:end]
    return ''.join(lines)


def unchecked_tests(code):
    """Tests that would not detect anything: no assertion and no expected exception, or hidden by skip/xfail."""
    problems = {}
    for node in ast.parse(code).body:
        if not (isinstance(node, ast.FunctionDef) and node.name.startswith('test_')):
            continue
        if any(isinstance(n, ast.Attribute) and n.attr in {'skip', 'skipif', 'xfail'} for d in node.decorator_list for n in ast.walk(d)):
            problems[node.name] = 'hidden by skip/xfail'
            continue
        asserts = any(isinstance(n, ast.Assert) and not isinstance(n.test, ast.Constant) for n in ast.walk(node))
        raises = any(isinstance(n, ast.Call) and ((isinstance(n.func, ast.Attribute) and n.func.attr == 'raises')
                                                  or (isinstance(n.func, ast.Name) and n.func.id == 'raises')) for n in ast.walk(node))
        if not asserts and not raises:
            problems[node.name] = 'checks nothing (no assertion or expected exception)'
    return problems


def finalize(path, code, record):
    """Remove tests that cannot detect a defect, recording why, instead of rejecting the whole file."""
    problems = unchecked_tests(code)
    if problems:
        code = remove_tests(code, set(problems))
        if record is not None:
            record['dropped'] = record.get('dropped', []) + [{'test': n, 'reason': why} for n, why in problems.items()]
            record['preview'] = {n: v for n, v in record.get('preview', {}).items() if n not in problems}
    if not test_names(code):
        raise ProviderError(f'No usable test remained in {path.split("/")[-1]}.')
    return code


def test_names(code):
    return [node.name for node in ast.parse(code).body if isinstance(node, ast.FunctionDef) and node.name.startswith('test_')]


class Verdict(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    test: str = Field(max_length=200)
    # Reasoning fields come first so the decision follows from stated evidence.
    test_expects: str = Field(min_length=1, max_length=400)
    code_does: str = Field(min_length=1, max_length=400)
    requirement: str = Field(min_length=1, max_length=600)
    verdict: str = Field(pattern='^(code_bug|wrong_expectation|unclear)$')
    confidence: str = Field(pattern='^(high|medium|low)$')
    explanation: str = Field(min_length=1, max_length=700)


class Triage(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    items: list[Verdict]


class ReasonedVerdict(BaseModel):
    """Same fields, but the conclusion is written before the label, so the label cannot contradict it."""
    model_config = ConfigDict(extra='forbid', strict=True)
    test: str = Field(max_length=200)
    test_expects: str = Field(min_length=1, max_length=400)
    code_does: str = Field(min_length=1, max_length=400)
    requirement: str = Field(min_length=1, max_length=600)
    explanation: str = Field(min_length=1, max_length=700)
    verdict: str = Field(pattern='^(code_bug|wrong_expectation|unclear)$')
    confidence: str = Field(pattern='^(high|medium|low)$')


class ReasonedTriage(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    items: list[ReasonedVerdict]


TRIAGE_PROMPT = (
    'You review failing automated tests for an engineer who may not be a programmer. For every failure, work in this order. '
    'test_expects: the exact sequence of steps the test performs and the outcome it asserts. '
    'code_does: what the product code actually does for that same sequence (trace it in the source). '
    'execution_trace, when present, records what every step of the test really returned and the object state before each line. '
    'It is ground truth: trust it over comments or variable names in the test (a comment saying "turns heater on" may be wrong). '
    'diagnostic_escaped shows non-ASCII characters as code points; when expected and actual text look identical, compare it '
    'and the documented examples character by character (for example \\u03bc Greek mu versus \\xb5 micro sign). '
    'requirement: quote the sentence(s) from the documentation, docstrings or comments that govern this exact sequence, '
    'or write "none found". Pay attention to conditions such as "until", "unless", "only when", and to the order of steps. '
    'Documented examples (docstring lines such as ">>> f(x)" followed by the output) are part of the requirement: when the '
    'code returns exactly what a documented example shows for that input, the code is right and a test expecting anything '
    'else is a wrong_expectation, even if another convention seems more standard. '
    'verdict: "code_bug" ONLY if the quoted requirement, applied to the exact sequence, demands the outcome the test asserts and the code does otherwise. '
    '"wrong_expectation" if the requirement (or the code\'s evident design when none is found) allows what the code does, if the test performs '
    'steps the requirement does not describe, or if the test invents API or values. "unclear" if no requirement governs the sequence and intent is ambiguous. '
    'confidence: "high" only when a quoted requirement decides it unambiguously. '
    'explanation: the final conclusion only (no working-out, no "wait", no self-corrections), two or three plain-language sentences without code jargon for the person: what was checked, what happened, which side is '
    'likely wrong and what to do next. Use the exact test names given. Return schema-valid JSON.')


def _clip_trace(trace, keep_end):
    """Python traces keep their start (unchanged behaviour). C/C++ traces keep their end, where loops finish and the
    result is decided, plus the first lines for orientation."""
    if len(trace) <= 6000 or not keep_end:
        return trace[:6000]
    return trace[:1500] + '\n... (middle of the trace left out) ...\n' + trace[-7500:]


def triage(source_context, files, failures, seconds, traces=None, reasoned=False, guidance=''):
    """Classify failures; failures is a list of {'test','path','detail'}; traces maps 'path::test' to step facts.
    reasoned=True asks for the conclusion before the verdict label (used for C/C++, where the label otherwise drifted)."""
    traces = traces or {}
    if not failures:
        return {'items': []}
    by_path = {}
    for item in failures:
        by_path.setdefault(item['path'], []).append(item)
    if reasoned:
        # C/C++ traces are long; a few failures per call keep every trace inside the model's context window.
        batches = {}
        for path, group in by_path.items():
            for start in range(0, len(group), 4):
                batches[(path, start)] = group[start:start + 4]
        groups = [(path, group) for (path, _), group in batches.items()]
    else:
        groups = list(by_path.items())
    items = []
    started = monotonic()
    for index, (path, group) in enumerate(groups):
        report('triage', f'Working out why {len(group)} test(s) fail…', index, len(groups))
        content = next((f['content'] for f in files if f['path'] == path), '')
        payload = {'test_file': {'path': path, 'source': content[:60000]}, 'product_sources': source_context,
                   'failures': [{'test': f['test'], 'diagnostic': (f['detail'] or '')[-3000:],
                                 'diagnostic_escaped': _escaped((f['detail'] or '')[-3000:]),
                                 'execution_trace': _clip_trace(traces.get(f['path'] + '::' + f['test'], 'not available'), reasoned)} for f in group]}
        prompt = TRIAGE_PROMPT + guidance + (' Write explanation before verdict, then choose the verdict that the explanation concludes: '
                                             'if the explanation says the code is correct, the verdict is wrong_expectation.' if reasoned else '')
        messages = [{'role': 'system', 'content': prompt}, {'role': 'user', 'content': json.dumps(payload)}]
        try:
            result = model_call(ReasonedTriage if reasoned else Triage, messages, max(60, 240 - (monotonic() - started) // 4), num_predict=4096, role='triage_model')
        except (ValueError, KeyError, TypeError):
            result = Triage(items=[])
        known = {f['test'] for f in group}
        seen = set()
        for verdict in result.items:
            if verdict.test in known and verdict.test not in seen:
                seen.add(verdict.test)
                items.append({**verdict.model_dump(), 'path': path})
        for missing in known - seen:
            items.append({'test': missing, 'path': path, 'verdict': 'unclear', 'confidence': 'low',
                          'explanation': 'The analysis did not return a verdict for this test. Read the failure detail and decide manually.'})
    return {'items': items, 'model': model_settings.model('triage_model')}


def source_context_for(catalog_modules, code, limit=60000):
    """Product modules imported by a test file, bounded for the model context."""
    imported = set()
    for node in ast.walk(ast.parse(code)):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    sources, size = [], 0
    for name, module in catalog_modules.items():
        if name in imported and size + len(module['source']) <= limit:
            sources.append({'path': module['id'], 'source': module['source']})
            size += len(module['source'])
    return sources


def _assess(path, code, outcome, catalog_modules, policy, tracer):
    preview, failing = {}, []
    for name, result in outcome['results'].items():
        preview[name] = {'status': result['status'], 'summary': failure_summary(result['detail']) if result['status'] != 'passed' else ''}
        if result['status'] in ('failed', 'error'):
            failing.append({'test': name, 'path': path, 'detail': result['detail']})
    verdicts = []
    if failing:
        files = [{'path': path, 'content': code}]
        traces = tracer(files, failing) if tracer else {}
        verdicts = triage(source_context_for(catalog_modules, code), files, failing, policy.generation_seconds, traces)['items']
        for verdict in verdicts:
            preview[verdict['test']].update({key: verdict[key] for key in ('verdict', 'confidence', 'explanation')})
    return preview, verdicts


ISOLATION_NOTE = ('ORDER-DEPENDENT: this test passes when run alone but fails together with the other tests, so it relies '
                  'on state left behind by earlier tests (shared module-level data, singletons, counters, files). Make it '
                  'independent: reset or recreate the state at its start using the API, and never assume ids or counts '
                  'produced by other tests. Original failure: ')


COMMON_MODE_NOTE = ('SHARED SETUP DEFECT: this and other tests fail with the identical error inside product code before '
                    'checking anything, so the shared way they build objects or mocks is wrong (for example a MagicMock '
                    'returned where a tuple, number or list is expected, or a patched constructor with the wrong return value). '
                    'Configure mocks with realistic return values matching how the product code uses them. Error: ')


def common_mode(outcome, exclude=(), minimum=3):
    """Many tests failing with one identical non-assertion error point to a shared test-setup mistake, not many bugs."""
    groups = {}
    for name, result in outcome['results'].items():
        if name in exclude or result['status'] not in ('failed', 'error'):
            continue
        found = LOCATION.findall(result['detail'] or '')
        if not found or found[-1][2].split('.')[-1] in ASSERTION_LIKE:
            continue
        groups.setdefault(failure_summary(result['detail']), []).append(name)
    shared = {}
    for summary, names in groups.items():
        if len(names) >= minimum:
            shared.update({n: COMMON_MODE_NOTE + summary for n in names})
    return shared


def order_dependent(path, code, outcome, trial, exclude=(), limit=12):
    """Failing tests that pass on their own depend on other tests' leftovers; treat them as test defects."""
    found = {}
    failing = [n for n, r in outcome['results'].items() if r['status'] in ('failed', 'error') and n not in exclude][:limit]
    for name in failing:
        try:
            alone = trial([{'path': path, 'content': code}], select=[path + '::' + name])
        except TypeError:  # a trial runner without selection support
            return found
        if alone['results'].get(name, {}).get('status') == 'passed':
            found[name] = ISOLATION_NOTE + failure_summary(outcome['results'][name]['detail'])
    return found


def suite_check(files, records, trial):
    """Run all draft files together. Tests that passed in their own file but fail alongside the others are victims of
    state leaked by another file; find the leaking tests and remove them, so the approved suite is reliable as a whole."""
    if len(files) < 2:
        return files, {}
    report('suite-check', 'Checking that the tests do not disturb each other…')
    expected = {(r['path'], n) for r in records for n, v in r.get('preview', {}).items() if v.get('status') == 'passed'}
    def victims_of(outcome_files, select=None):
        outcome = trial(outcome_files, select=select)
        return {(p, n) for (p, n) in expected if p in {f['path'] for f in outcome_files}
                and outcome['results'].get(n, {}).get('status') in ('failed', 'error')}
    victims = victims_of(files)
    if not victims:
        return files, {'together': 'all passed tests still pass together'}
    victim_paths = {p for p, _ in victims}
    victim_files = [f for f in files if f['path'] in victim_paths]
    removed = []
    for candidate in [f for f in files if f['path'] not in victim_paths]:
        if not victims_of([candidate] + victim_files):
            continue
        leaking = []
        for name in test_names(candidate['content']):
            # The candidate test on its own, followed by the victim files: does it break them?
            select = [candidate['path'] + '::' + name] + [f['path'] for f in victim_files]
            if victims_of([candidate] + victim_files, select=select):
                leaking.append(name)
        if leaking:
            candidate['content'] = remove_tests(candidate['content'], set(leaking))
            removed += [{'test': n, 'path': candidate['path']} for n in leaking]
            for record in records:
                if record['path'] == candidate['path']:
                    record['dropped'] = record.get('dropped', []) + [{'test': n, 'reason': 'changes shared state (for example an active language or a mock left in place) and breaks other tests'} for n in leaking]
                    record['preview'] = {k: v for k, v in record['preview'].items() if k not in leaking}
    files = [f for f in files if test_names(f['content'])]
    remaining = victims_of(files)
    for record in records:
        for path, name in remaining:
            if record['path'] == path and name in record['preview']:
                record['preview'][name].update({'status': 'failed', 'summary': 'Passes alone but fails when the whole suite runs (shared state).'})
    return files, {'victims': len(victims), 'removed_leaky_tests': removed, 'still_interfering': sorted(f'{p}::{n}' for p, n in remaining)}


def self_check(path, code, trial, repair, catalog_modules, policy, tracer=None, correct=None):
    """Run a generated file, repair tests that crash in their own code, drop what cannot be repaired,
    and explain the remaining disagreements. Returns (code, record) or raises ProviderError."""
    record = {'path': path, 'rounds': 0, 'repaired': [], 'dropped': [], 'preview': {}}
    ever_broken = set()
    repair_failed = False
    for round_number in range(MAX_REPAIR_ROUNDS + 1):
        report('self-check', 'Trying the new tests on your code…' if round_number == 0 else 'Trying the repaired tests on your code…')
        outcome = trial([{'path': path, 'content': code}])
        broken = {name: result['detail'] for name, result in outcome['results'].items()
                  if test_side_failure(result['status'], result['detail'], path)}
        broken.update(order_dependent(path, code, outcome, trial, exclude=set(broken)))
        broken.update(common_mode(outcome, exclude=set(broken)))
        if outcome['collection_error']:
            note = crash_note(outcome['collection_error'])
            broken = {'__file__': (note + '\n' if note else '') + outcome['collection_error']}
        if not broken:
            break
        ever_broken.update(name for name in broken if name != '__file__')
        if round_number == MAX_REPAIR_ROUNDS or repair_failed:
            if '__file__' in broken and crash_note(broken['__file__']):
                # The whole process dies, so run each test in its own process and keep those that do not crash.
                report('repair', 'Some tests crash the program; separating them out…')
                crashing = []
                for name in test_names(code):
                    alone = trial([{'path': path, 'content': code}], select=[path + '::' + name])
                    if alone['collection_error'] or name not in alone['results']:
                        crashing.append(name)
                if crashing and len(crashing) < len(test_names(code)):
                    reason = 'crashes the test process (it reaches real hardware or driver code; see the crash note)'
                    record['dropped'] = [{'test': n, 'reason': reason} for n in crashing]
                    code = remove_tests(code, set(crashing))
                    outcome = trial([{'path': path, 'content': code}])
                    if not outcome['collection_error']:
                        break
            if '__file__' in broken:
                note = crash_note(broken['__file__'])
                raise ProviderError('The generated file could not be loaded after repair: ' + (note[:400] if note else failure_summary(broken['__file__'])))
            record['dropped'] = [{'test': name, 'reason': failure_summary(detail)} for name, detail in broken.items()]
            code = remove_tests(code, set(broken))
            if not test_names(code):
                raise ProviderError('Every generated test crashed in its own code; none were kept.')
            outcome = trial([{'path': path, 'content': code}])
            break
        record['rounds'] = round_number + 1
        report('repair', f'Fixing {len(broken)} test(s) that were written incorrectly…')
        try:
            repaired = repair(code, broken)
        except ProviderError:
            repaired = None
        if repaired is None or not test_names(repaired):
            # A failed repair never costs the tests that already work: keep the draft and remove only the broken ones.
            repair_failed = True
            continue
        code = repaired
    record['repaired'] = sorted(ever_broken - {item['test'] for item in record['dropped']})
    record['preview'], verdicts = _assess(path, code, outcome, catalog_modules, policy, tracer)
    # When the judge is certain an expectation contradicts a quoted documented rule, the writer gets one chance to
    # align that test with the rule. Accepted only if nothing else changes; every change is listed for the reviewer.
    candidates = [v for v in verdicts if v['verdict'] == 'wrong_expectation' and v['confidence'] == 'high'
                  and v.get('requirement', '').strip().lower() not in ('', 'none found', 'none')]
    record['corrected_to_spec'] = []
    if correct and candidates:
        report('correct', f'Correcting {len(candidates)} test(s) to match the documented rules…')
        try:
            proposed = correct(code, candidates)
            if set(test_names(proposed)) == set(test_names(code)):
                retry = trial([{'path': path, 'content': proposed}])
                before = {n: r['status'] for n, r in outcome['results'].items()}
                after = {n: r['status'] for n, r in retry['results'].items()}
                targeted = {c['test'] for c in candidates}
                untouched_stable = all(after.get(n) == s for n, s in before.items() if n not in targeted)
                fixed = [c for c in candidates if after.get(c['test']) == 'passed']
                if not retry['collection_error'] and untouched_stable and fixed:
                    code, outcome = proposed, retry
                    record['preview'], _ = _assess(path, code, outcome, catalog_modules, policy, tracer)
                    record['corrected_to_spec'] = [{'test': c['test'], 'rule': c['requirement'][:400], 'reason': c['explanation'][:400]} for c in fixed]
        except (ProviderError, ValueError, SyntaxError):
            pass  # keep the original draft and its verdicts for the reviewer
    return code, record


REPAIR_INSTRUCTION = (
    'Some tests in your file crash in their own code, so they say nothing about the product. Typical causes: an import or '
    'name that does not exist, calling the API with the wrong signature, misconfigured mocks. Fix ONLY the listed tests using the '
    'real API shown in the sources. Keep every other test byte-for-byte identical. Never weaken or change an expected value just '
    'to make a test pass; if the intended behaviour cannot be tested correctly, remove that test and its scenario. '
    'Return the complete file in the same JSON schema.')

SPEC_INSTRUCTION = (
    'An independent reviewer found that the listed tests contradict the module\'s documented rules. For each, the governing '
    'rule is quoted. Rewrite ONLY those tests so their expectations follow the quoted rule exactly (watch strict versus '
    'inclusive boundaries and the order of steps). Keep every other test byte-for-byte identical and keep all test names. '
    'Return the complete file in the same JSON schema.')

CORRECTION_INSTRUCTION = (
    'An engineer reviewed the behaviour statements and corrected some expectations. Rewrite ONLY the listed tests so they verify '
    'the corrected behaviour, update their scenario descriptions to match, and keep every other test byte-for-byte identical. '
    'Return the complete file in the same JSON schema.')
