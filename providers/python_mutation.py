"""Test strength by mutation: plant one small, realistic bug at a time and see if the tests notice.

A mutant is "caught" when at least one test that passes on the original code
fails or errors on the mutated code. A mutant that survives marks behaviour the
tests do not really check, even if the line is covered. Only lines the tests
actually execute are mutated, so survivors are weak assertions, not missing
coverage (missing lines are reported separately).
"""
import ast
from pathlib import Path

COMPARE_SWAPS = {ast.Lt: '<=', ast.LtE: '<', ast.Gt: '>=', ast.GtE: '>', ast.Eq: '!=', ast.NotEq: '=='}
COMPARE_TEXT = {ast.Lt: '<', ast.LtE: '<=', ast.Gt: '>', ast.GtE: '>=', ast.Eq: '==', ast.NotEq: '!='}
BINOP_SWAPS = {ast.Add: ('+', '-'), ast.Sub: ('-', '+'), ast.Mult: ('*', '/'), ast.Div: ('/', '*'), ast.FloorDiv: ('//', '/'), ast.Mod: ('%', '//')}
BOOL_SWAPS = {ast.And: ('and', 'or'), ast.Or: ('or', 'and')}


def _between(line, start, end, token):
    """Column of an operator token between two sub-expressions on one line."""
    segment = line[start:end]
    index = segment.find(token)
    return start + index if index >= 0 else None


def mutants(source, executed_lines, limit=40):
    """Yield single-token edits: (line, column, old_text, new_text, description)."""
    lines = source.splitlines()
    tree = ast.parse(source)
    found = []

    def add(node, col, old, new, what):
        line = node.lineno
        if col is None or line not in executed_lines:
            return
        text = lines[line - 1]
        if text[col:col + len(old)] != old:
            return
        found.append({'line': line, 'col': col, 'old': old, 'new': new, 'what': what, 'code': text.strip()[:160]})

    for node in ast.walk(tree):
        if getattr(node, 'lineno', None) != getattr(node, 'end_lineno', None):
            if not isinstance(node, (ast.Compare, ast.BinOp, ast.BoolOp)):
                continue
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and node.lineno == node.end_lineno:
            op = type(node.ops[0])
            if op in COMPARE_SWAPS:
                left, right = node.left, node.comparators[0]
                old = COMPARE_TEXT[op]
                col = _between(lines[node.lineno - 1], left.end_col_offset, right.col_offset, old)
                add(node, col, old, COMPARE_SWAPS[op], f'`{old}` changed to `{COMPARE_SWAPS[op]}`')
        elif isinstance(node, ast.BinOp) and type(node.op) in BINOP_SWAPS and node.lineno == node.end_lineno:
            old, new = BINOP_SWAPS[type(node.op)]
            col = _between(lines[node.lineno - 1], node.left.end_col_offset, node.right.col_offset, old)
            add(node, col, old, new, f'`{old}` changed to `{new}`')
        elif isinstance(node, ast.BoolOp) and type(node.op) in BOOL_SWAPS and node.lineno == node.values[1].lineno:
            old, new = BOOL_SWAPS[type(node.op)]
            col = _between(lines[node.lineno - 1], node.values[0].end_col_offset, node.values[1].col_offset, old)
            add(node, col, old, new, f'`{old}` changed to `{new}`')
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            add(node, node.col_offset, 'not ', '', '`not` removed')
        elif isinstance(node, ast.Constant) and node.lineno == node.end_lineno:
            if node.value is True:
                add(node, node.col_offset, 'True', 'False', '`True` changed to `False`')
            elif node.value is False:
                add(node, node.col_offset, 'False', 'True', '`False` changed to `True`')
            elif type(node.value) is int and 0 <= node.value < 10**9:
                old = lines[node.lineno - 1][node.col_offset:node.end_col_offset]
                if old.isdigit():
                    add(node, node.col_offset, old, str(node.value + 1), f'number `{old}` changed to `{node.value + 1}`')
        elif isinstance(node, ast.Return) and node.value is not None and node.lineno == node.end_lineno \
                and not (isinstance(node.value, ast.Constant) and node.value.value is None):
            old = lines[node.lineno - 1][node.value.col_offset:node.value.end_col_offset]
            add(node.value, node.value.col_offset, old, 'None', 'returns `None` instead of the computed value')
    unique = {(m['line'], m['col'], m['new']): m for m in found}
    ordered = sorted(unique.values(), key=lambda m: (m['line'], m['col']))
    if len(ordered) <= limit:
        return ordered
    step = len(ordered) / limit  # spread the sample over the whole module
    return [ordered[int(i * step)] for i in range(limit)]


def apply(source, mutant):
    lines = source.splitlines(keepends=True)
    text = lines[mutant['line'] - 1]
    lines[mutant['line'] - 1] = text[:mutant['col']] + mutant['new'] + text[mutant['col'] + len(mutant['old']):]
    return ''.join(lines)


def plain(mutant, path):
    return f"If line {mutant['line']} of {Path(path).name} had {mutant['what']} — `{mutant['code']}` — no test would notice."
