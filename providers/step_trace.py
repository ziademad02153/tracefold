"""Record what each step of a test actually did, as facts for failure analysis.

Runs inside the project environment. For one test function it records the value
returned by every call statement and the public state of local objects before
each line. Comments in a test can be wrong ("# turn heater on"); the trace
cannot. Tests that take fixtures are not traced.
"""
import ast
import sys
import types

MAX_STEPS = 80


def short(value, limit=120):
    try:
        text = repr(value)
    except Exception:  # repr of project objects may itself fail
        text = '<unrepresentable ' + type(value).__name__ + '>'
    text = text if len(text) <= limit else text[:limit] + '…'
    if any(ord(c) > 127 for c in text):  # make look-alike characters distinguishable
        text += ' [code points: ' + text.encode('ascii', 'backslashreplace').decode()[:limit] + ']'
    return text


def state_of(frame_locals):
    state = {}
    for name, value in frame_locals.items():
        if name.startswith('_') or isinstance(value, (types.ModuleType, types.FunctionType, type)):
            continue
        attributes = getattr(value, '__dict__', None)
        if isinstance(attributes, dict) and attributes and not isinstance(value, type):
            for key, item in list(attributes.items())[:10]:
                if not key.startswith('_'):
                    state[f'{name}.{key}'] = short(item, 60)
        else:
            state[name] = short(value, 60)
    return state


class _Record(ast.NodeTransformer):
    def visit_Expr(self, node):
        if isinstance(node.value, ast.Call):
            node.value = ast.Call(func=ast.Name('__tracefold_step', ast.Load()),
                                  args=[ast.Constant(node.lineno), node.value], keywords=[])
        return node


def trace(path, module_name, test_name):
    source = open(path, encoding='utf-8').read()
    lines = source.splitlines()
    tree = ast.parse(source)
    function = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == test_name), None)
    if function is None:
        return {'error': 'Test function not found.'}
    if function.args.args or function.args.kwonlyargs:
        return {'error': 'Test uses fixtures; no trace recorded.'}
    _Record().visit(function)
    ast.fix_missing_locations(tree)
    steps = []

    def step(line, value):
        if len(steps) < MAX_STEPS:
            steps.append({'line': line, 'code': lines[line - 1].strip()[:160], 'returned': short(value)})
        return value

    namespace = {'__name__': module_name, '__file__': path, '__tracefold_step': step}
    exec(compile(tree, path, 'exec'), namespace)
    target = namespace[test_name].__code__
    before = {}

    def tracer(frame, event, arg):
        if frame.f_code is not target:
            return None
        def local(frame, event, arg):
            if event == 'line' and len(steps) < MAX_STEPS:
                current = state_of(frame.f_locals)
                changed = {k: v for k, v in current.items() if before.get(k) != v}
                before.clear(); before.update(current)
                if changed:
                    steps.append({'line': frame.f_lineno, 'state_before_line': changed})
            return local
        return local

    outcome = 'completed'
    sys.settrace(tracer)
    try:
        namespace[test_name]()
    except BaseException as failure:  # the assertion or exception that failed the test
        outcome = type(failure).__name__ + ': ' + short(str(failure), 300)
    finally:
        sys.settrace(None)
    return {'steps': steps, 'outcome': outcome}


def as_text(result):
    if 'error' in result:
        return result['error']
    rows = []
    for item in result['steps']:
        if 'returned' in item:
            rows.append(f"line {item['line']}: `{item['code']}` returned {item['returned']}")
        else:
            rows.append(f"before line {item['line']}: " + ', '.join(f'{k}={v}' for k, v in item['state_before_line'].items()))
    rows.append('outcome: ' + result['outcome'])
    return '\n'.join(rows)
