"""Test strength for C/C++ by mutation: plant one small, realistic firmware bug at a time.

Same contract as the Python version: a mutant is caught when a test that passes on the
original code fails, crashes or no longer builds. Edits are token-level and limited to
code (comments, strings and preprocessor lines are never touched).
"""
import re
from pathlib import Path

# (pattern, replacement, description). Patterns are matched on code with comments and strings blanked out.
OPERATORS = [
    (r'==', '!=', '`==` changed to `!=`'),
    (r'!=', '==', '`!=` changed to `==`'),
    (r'(?<![<>=!-])<=(?!=)', '<', '`<=` changed to `<` (boundary)'),
    (r'(?<![<>=!-])>=(?!=)', '>', '`>=` changed to `>` (boundary)'),
    (r'(?<![<>=-])<(?![<=])', '<=', '`<` changed to `<=` (boundary)'),
    (r'(?<![<>=-])>(?![>=])', '>=', '`>` changed to `>=` (boundary)'),
    (r'&&', '||', '`&&` changed to `||`'),
    (r'\|\|', '&&', '`||` changed to `&&`'),
    (r'(?<=\s)\+(?=\s)', '-', '`+` changed to `-`'),
    (r'(?<=\s)-(?=\s)', '+', '`-` changed to `+`'),
    (r'\|=', '&=', 'bit set `|=` changed to `&=`'),
    (r'&=\s*~', '|= ', 'bit clear `&= ~` changed to bit set `|=`'),
    (r'\+\+', '--', '`++` changed to `--`'),
    (r'<<', '>>', 'shift `<<` changed to `>>`'),
    (r'(?<![\w.])true\b', 'false', '`true` changed to `false`'),
    (r'(?<![\w.])false\b', 'true', '`false` changed to `true`'),
]
NUMBER = re.compile(r'(?<![\w.])(\d+)([uUlL]*)(?![\w.])')
CALL_STATEMENT = re.compile(r'^(\s*)([A-Za-z_]\w*(?:(?:->|\.)\w+)*\s*\([^;{}]*\))\s*;\s*$')
CONTROL = ('if', 'while', 'for', 'switch', 'return', 'sizeof', 'case', 'do', 'else')


def blank(source):
    """Source with comments and string/char literals replaced by spaces, keeping every column in place."""
    out, i, n = list(source), 0, len(source)
    while i < n:
        two = source[i:i + 2]
        if two == '//':
            while i < n and source[i] != '\n':
                out[i] = ' '; i += 1
        elif two == '/*':
            end = source.find('*/', i + 2)
            end = n if end < 0 else end + 2
            for j in range(i, end):
                if source[j] != '\n':
                    out[j] = ' '
            i = end
        elif source[i] in '"\'':
            quote, j = source[i], i + 1
            while j < n and source[j] != quote and source[j] != '\n':
                j += 2 if source[j] == '\\' else 1
            for k in range(i, min(j + 1, n)):
                out[k] = ' '
            i = j + 1
        else:
            i += 1
    return ''.join(out)


def mutants(source, executed_lines, limit=40):
    lines = source.splitlines()
    code_lines = blank(source).splitlines()
    found = []
    for number, code in enumerate(code_lines, start=1):
        if number not in executed_lines:
            continue
        stripped = code.strip()
        if not stripped or stripped.startswith('#') or stripped in ('{', '}', '};'):
            continue
        text = lines[number - 1]
        # Declarations with templates or includes make < and > ambiguous; leave those lines' angle brackets alone.
        angle_ok = 'template' not in code and '<' not in code.split('(')[0] or re.search(r'\b(if|while|for|return)\b', code)
        for pattern, new, what in OPERATORS:
            if ('<' in pattern or '>' in pattern) and pattern not in ('<<',) and not angle_ok:
                continue
            for match in re.finditer(pattern, code):
                old = text[match.start():match.end()]
                found.append({'line': number, 'col': match.start(), 'old': old, 'new': new, 'what': what, 'code': text.strip()[:160]})
        if re.search(r'\b(if|while|return|case)\b|[<>=]=?', code):
            for match in NUMBER.finditer(code):
                value = int(match.group(1))
                if value < 10**9 and not re.search(r'\[\s*$', code[:match.start()]):
                    old = text[match.start(1):match.end(1)]
                    found.append({'line': number, 'col': match.start(1), 'old': old, 'new': str(value + 1),
                                  'what': f'number `{old}` changed to `{value + 1}`', 'code': text.strip()[:160]})
        call = CALL_STATEMENT.match(code)
        if call and call.group(2).split('(')[0].strip() not in CONTROL:
            start = len(call.group(1))
            body = text[start:].rstrip()
            found.append({'line': number, 'col': start, 'old': body, 'new': ';', 'what': 'the call `' + body.split('(')[0] + '(…)` removed',
                          'code': text.strip()[:160]})
    unique = {(m['line'], m['col'], m['new']): m for m in found}
    ordered = sorted(unique.values(), key=lambda m: (m['line'], m['col']))
    if len(ordered) <= limit:
        return ordered
    step = len(ordered) / limit  # spread the sample over the whole module
    return [ordered[int(i * step)] for i in range(limit)]


def apply(source, mutant):
    lines = source.splitlines(keepends=True)
    text = lines[mutant['line'] - 1]
    if text[mutant['col']:mutant['col'] + len(mutant['old'])] != mutant['old']:
        raise ValueError('Mutant does not match the source line.')
    lines[mutant['line'] - 1] = text[:mutant['col']] + mutant['new'] + text[mutant['col'] + len(mutant['old']):]
    return ''.join(lines)


def plain(mutant, path):
    return f"If line {mutant['line']} of {Path(path).name} had {mutant['what']} — `{mutant['code']}` — no test would notice."
