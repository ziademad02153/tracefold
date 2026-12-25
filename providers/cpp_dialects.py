"""Turns the C that microcontroller vendors' compilers accept into C that GCC accepts on a PC.

Compilers for 8- and 16-bit chips add their own words to C: `sbit LED = P1^3;`, `void tick(void) interrupt 1`, `@far @interrupt`,
`volatile char PA_ODR @0x5000;`, `P1.3 = 1;`, `_asm ... _endasm`. Each is rewritten to plain C with the same effect on
memory, and every line keeps its number, so coverage, traces and messages point at the line the engineer wrote. The project's
files are never changed: only the copy that is built.

Standard library only: this file also runs inside the container, for headers that come with the toolchain there.
"""
import re
from pathlib import PurePosixPath

VERSION = 3  # part of the identity of a prepared copy: raise it when a rewrite changes

SOURCE = ('.c', '.cpp', '.cc', '.cxx', '.ino')
HEADER = ('.h', '.hpp', '.hh', '.hxx', '.inc')

_HIDDEN = re.compile(r'//[^\n]*|/\*.*?(?:\*/|\Z)|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'', re.S)


def blank(text):
    """The code with comments, strings and character constants replaced by spaces; every other character stays in place."""
    return _HIDDEN.sub(lambda m: re.sub(r'[^\n]', ' ', m.group()), text)


class _Text:
    """A source file being rewritten. Patterns look at the blanked code; edits apply to the real text."""

    def __init__(self, text):
        self.text = text
        self.code = blank(text)

    def replace(self, spans):
        """spans: (start, end, new text). Line breaks inside a replaced part are kept."""
        spans = sorted(spans, key=lambda s: s[0])
        out, position = [], 0
        for start, end, new in spans:
            if start < position:
                continue  # overlaps an earlier edit
            out.append(self.text[position:start])
            removed = self.text[start:end]
            missing = removed.count('\n') - new.count('\n')
            # A macro goes on over lines that end in a backslash; those endings stay as they are.
            out.append(new + (''.join(re.findall(r'\\?\r?\n', removed)[-missing:]) if missing > 0 else ''))
            position = end
        out.append(self.text[position:])
        self.text = ''.join(out)
        self.code = blank(self.text)

    def sub(self, pattern, new, flags=re.M):
        spans = []
        for match in re.finditer(pattern, self.code, flags):
            value = new(match) if callable(new) else match.expand(new) if '\\' in new else new
            if value is not None:
                spans.append((match.start(), match.end(), value))
        if spans:
            self.replace(spans)

    def depth(self, position):
        return self.code.count('{', 0, position) - self.code.count('}', 0, position)

    def closing(self, position, opening='{', closing='}'):
        """Position after the bracket that closes the one at `position`."""
        level = 0
        for index in range(position, len(self.code)):
            if self.code[index] == opening:
                level += 1
            elif self.code[index] == closing:
                level -= 1
                if level == 0:
                    return index + 1
        return None


# ---------------------------------------------------------------- numbers and addresses

def number(text):
    text = text.strip().strip('()').strip()
    match = re.fullmatch(r'(0[xX][0-9A-Fa-f]+|0[bB][01]+|\d+)[uUlL]*', text)
    if not match:
        return None
    digits = match.group(1)
    if digits[:2].lower() == '0x':
        return int(digits, 16)
    if digits[:2].lower() == '0b':
        return int(digits, 2)
    return int(digits, 8) if len(digits) > 1 and digits[0] == '0' and digits.isdigit() and '8' not in digits and '9' not in digits else int(digits)


def _address(text, constants):
    """The value of `0x5000`, `PORT_BASE` or `(PORT_BASE + 4)` when it can be told from the source."""
    text = text.strip()
    value = number(text)
    if value is not None:
        return value
    total = 0
    for part in re.split(r'\+', text.strip('() ')):
        value = number(part)
        if value is None:
            value = constants.get(part.strip())
        if value is None:
            return None
        total += value
    return total


# Registers of the 8051 core, present in every derivative (name, address).
SFR_8051 = {'P0': 0x80, 'SP': 0x81, 'DPL': 0x82, 'DPH': 0x83, 'PCON': 0x87, 'TCON': 0x88, 'TMOD': 0x89, 'TL0': 0x8A, 'TL1': 0x8B, 'TH0': 0x8C,
            'TH1': 0x8D, 'P1': 0x90, 'SCON': 0x98, 'SBUF': 0x99, 'P2': 0xA0, 'IE': 0xA8, 'P3': 0xB0, 'IP': 0xB8, 'T2CON': 0xC8, 'RCAP2L': 0xCA,
            'RCAP2H': 0xCB, 'TL2': 0xCC, 'TH2': 0xCD, 'PSW': 0xD0, 'ACC': 0xE0, 'B': 0xF0}


class Symbols:
    """Names that stand for a fixed address: {name: (space, address)}; space is 'low' (data memory) or 'sfr' (8051)."""

    def __init__(self):
        self.placed = {}

    def place(self, name, space, address):
        self.placed.setdefault(name, [space, address])


# ---------------------------------------------------------------- assembly blocks

def _asm_call(text, body, position):
    """A block of assembly inside a function becomes a call that records its first instruction."""
    if text.depth(position) <= 0:
        return ''
    first = next((line.strip() for line in re.sub(r'/\*.*?\*/|(?://|;)[^\n]*', '', body, flags=re.S).splitlines() if line.strip()), '')
    first = re.sub(r'[^ -~]|["\\]', ' ', first)[:80].strip()
    return f'tf_asm("{first}");' if first else ';'


def _assembly(text):
    spans = []
    # #asm ... #endasm (Cosmic, HI-TECH, CodeVision) and #pragma asm ... #pragma endasm (Keil C51, Raisonance)
    for match in re.finditer(r'^[ \t]*#[ \t]*(?:pragma[ \t]+)?asm\b[^\n]*\n(.*?)^[ \t]*#[ \t]*(?:pragma[ \t]+)?end_?asm\b[^\n]*', text.code, re.M | re.S | re.I):
        body = text.text[match.start(1):match.end(1)]
        spans.append((match.start(), match.end(), _asm_call(text, body, match.start())))
    if spans:
        text.replace(spans)
    # _asm ... _endasm; and __asm ... __endasm; (SDCC, Microchip C18)
    spans = []
    for match in re.finditer(r'\b_{1,2}asm\b(?!\s*[({"])(.*?)\b_{1,2}endasm\b[ \t]*;?', text.code, re.S):
        body = text.text[match.start(1):match.end(1)]
        spans.append((match.start(), match.end(), _asm_call(text, body, match.start())))
    if spans:
        text.replace(spans)
    # __asm int name(int a) { instructions } (Arm Compiler 5): a whole function in assembly becomes a declaration, so it is faked.
    spans = []
    for match in re.finditer(r'\b__asm\s+((?:[A-Za-z_]\w*[\s\*]+)+[A-Za-z_]\w*\s*\([^(){};]*\))\s*\{', text.code):
        end = text.closing(match.end() - 1)
        if end:
            spans.append((match.start(), end, re.sub(r'\s*\r?\n\s*', ' ', text.text[match.start(1):match.end(1)]) + ';'))
    if spans:
        text.replace(spans)
    # asm { ... } and __asm { ... } (CodeWarrior, Arm Compiler 5, TASKING)
    spans = []
    for match in re.finditer(r'\b(?:__asm|asm|_asm)\s*(?:volatile\s*)?\{', text.code):
        end = text.closing(match.end() - 1)
        if end:
            spans.append((match.start(), end, _asm_call(text, text.text[match.end():end - 1], match.start())))
    if spans:
        text.replace(spans)
    # asm nop;  __asm CLI  (CodeWarrior, TASKING): one instruction without brackets
    spans = []
    for match in re.finditer(r'\b(?:asm|__asm|_asm)[ \t]+(?!volatile\b|__volatile\b|__volatile__\b|goto\b|inline\b|__inline\b|void\b|int\b|unsigned\b|static\b|uint)([A-Za-z][^;\n"(){}]*)(;?)', text.code):
        if text.depth(match.start()) > 0:
            spans.append((match.start(), match.end(), _asm_call(text, match.group(1), match.start())))
    if spans:
        text.replace(spans)
    # _asm("...") is a call in Cosmic C; the text stays visible to tests like GCC's own asm("...").
    text.sub(r'\b_asm(?=\s*\()', 'tf_asm_value')
    # register uint32_t sp asm("sp");  registers of another processor
    spans = []
    for match in re.finditer(r'\bregister\b[^;={}()]*?(\b(?:asm|__asm|__asm__)\s*\([^)]*\))', text.code):
        spans.append((match.start(1), match.end(1), ''))
    if spans:
        text.replace(spans)


def _assembly_functions(text):
    """#pragma inline_asm name (CC-RL, CC-RX): the body of that function is assembly text."""
    names = set()
    for match in re.finditer(r'^[ \t]*#[ \t]*pragma[ \t]+inline_asm\b[ \t]*\(?([^\n)]*)', text.code, re.M):
        names |= set(re.findall(r'[A-Za-z_]\w*', match.group(1)))
    spans = []
    for name in names:
        for match in re.finditer(r'\b' + re.escape(name) + r'\s*\([^(){};]*\)\s*\{', text.code):
            end = text.code.find('}', match.end())
            if end > 0 and not text.code[match.end():end].lstrip().startswith('tf_asm'):
                line = text.code[text.code.rfind(';', 0, match.start()) + 1:match.start()]
                result = '' if re.search(r'\bvoid\s*(?:__\w+\s*)*$', line) else ' return 0;'
                body = re.sub(r'[^ -~]|["\\]', ' ', next((l.strip() for l in text.text[match.end():end].splitlines() if l.strip()), ''))[:80].strip()
                spans.append((match.end(), end, f' tf_asm("{body}");{result} '))
    if spans:
        text.replace(spans)


# ---------------------------------------------------------------- interrupt functions

def _interrupts(text):
    # void tick(void) interrupt 1 using 2 (Keil C51);  ) __interrupt(1) __using(2) __naked (SDCC)
    word = r'(?:small|compact|large|reentrant|__reentrant|__critical|__naked|__trap|__banked|__nonbanked|_task_\s+\w+|_priority_\s+\w+|' \
           r'__sdcccall\s*\(\s*\d\s*\)|__z88dk_\w+|' \
           r'interrupt\s+(?:\w+|\([^()]*\))|using\s+\w+|__interrupt\s+\w+|__interrupt\s*(?:\(\s*[^()]*(?:\([^()]*\))?[^()]*\))?|__using\s*\(\s*\w+\s*\)|interrupt(?=\s*(?:[{;]|$)))'
    text.sub(r'(\))((?:[ \t]*(?:\r?\n[ \t]*)?' + word + r')+)(?=\s*(?:[{;]|$))', lambda m: ')')
    # void __interrupt(high_priority) isr(void), __interrupt() (XC8);  interrupt 7 void f(void), interrupt VectorNumber_Vx void f(void) (CodeWarrior)
    text.sub(r'\b__interrupt\s*\([^()]*(?:\([^()]*\)[^()]*)*\)(?=\s*[\w\*])', '')
    text.sub(r'\binterrupt\s+(?:\w+\s+)?(?=(?:near\s+|far\s+|__near\s+|__far\s+)?void\b)', '')
    text.sub(r'\bvoid\s+interrupt\s+(?:\d+\s+|low_priority\s+|high_priority\s+|VectorNumber_\w+\s+|@\s*\w+\s+)?(?=[A-Za-z_]\w*\s*\()', 'void ')
    # Interrupt handlers are often `static`: the hardware calls them, so a test must be able to call them too.
    names = set(re.findall(r'^[ \t]*#[ \t]*pragma[ \t]+(?:rtos_)?interrupt\w*[ \t]*\(?[ \t]*(?:INT\w+[ \t]+|\w+[ \t]+(?=\w+[ \t]*$))?([A-Za-z_]\w*)', text.code, re.M))
    for name in names:
        text.sub(r'\bstatic\s+(?=(?:__\w+\s+)*void\s+(?:__\w+\s+)*' + re.escape(name) + r'\s*\()', '')
        text.sub(r'(__interrupt\s+)static\s+(?=(?:__\w+\s+)*void\b)', r'\1')
    text.sub(r'\bstatic\s+(__interrupt\s+(?:__\w+\s+)*void\b)', r'\1')
    text.sub(r'(\b__interrupt\s+)static\s+(?=(?:__\w+\s+)*void\b)', r'\1')
    text.sub(r'\b__interrupt\b(?!\s*\()', '')
    # __attribute__((interrupt, no_auto_psv)): on a PC compiler this word means something else and is refused.
    if '__attribute' not in text.code:
        return
    text.sub(r'\b__attribute(?:__)?\s*\(\s*\(((?:[^()]|\((?:[^()]|\([^()]*\))*\))*)\)\s*\)', _attribute)


def _attribute(match):
    inside = match.group(1)
    if not re.search(r'\b(?:__)?(?:interrupt|signal|isr|naked|interrupt_handler|IRQ|exception)(?:__)?\b', inside):
        return None
    parts, level, current = [], 0, ''
    for ch in inside + ',':
        level += {'(': 1, ')': -1}.get(ch, 0)
        if ch == ',' and level == 0:
            parts.append(current.strip())
            current = ''
        else:
            current += ch
    kept = [p for p in parts if p and not re.match(r'(?:__)?(?:interrupt|signal|isr|naked|interrupt_handler|IRQ|exception|no_auto_psv|auto_psv|shadow|save|preprologue|irq|context|at_vector|nomips16|vector|base)(?:__)?\b', p)]
    return '__attribute__((' + ', '.join(kept) + '))' if kept else ''


# ---------------------------------------------------------------- registers, bits and fixed addresses

def _statement(code, position):
    """Start of the declaration around `position` and its end (the ';' or '=' or '{' after it)."""
    start = max(code.rfind(ch, 0, position) for ch in ';{}')
    line = code.rfind('\n', 0, position)
    # A preprocessor line above ends the previous declaration as well.
    while line > start:
        begin = code.rfind('\n', 0, line) + 1
        if code[begin:line].lstrip().startswith('#') and not code[begin:line].rstrip().endswith('\\'):
            start = line
            break
        line = begin - 1
    end = next((i for i in range(position, len(code)) if code[i] in ';={'), len(code))
    return start + 1, end


STORAGE = re.compile(r'\b(?:extern|static|__no_init|__root|register|auto|__persistent|persistent|__eeprom|eeprom)\b\s*')


def _placed(text, symbols, constants, space, header):
    """`volatile char PA_ODR @0x5000;`, `unsigned char x __at(0x20);`, `char xdata y _at_ 0x8000;`: the name becomes an alias of
    that address. With an initial value, or when the address is not known, it stays an ordinary variable."""
    spans = []
    pattern = r'@\s*(?P<a>\([^()]*\)|0[xX][0-9A-Fa-f]+[uUlL]*|[A-Za-z_]\w*(?:\s*\+\s*\w+)*|\d+)?\s*(?P<bit>:\s*\d+)?|\b__at\s*\(?\s*(?P<b>[^();]+?)\s*(?:\)|(?=\s+(?:unsigned|signed|char|int|long|volatile|const|uint\w*|[A-Z]\w*\b)))|\b_at_\s+(?P<c>\w+)|\bat\s+(?P<d>0[xX][0-9A-Fa-f]+)\s+(?:hreg|sfr)\b'
    for match in re.finditer(pattern, text.code):
        written = next((match.group(g) for g in 'abcd' if match.group(g)), '')
        start, end = _statement(text.code, match.start())
        if any(s <= start < e for s, e, _ in spans):
            continue
        inside_function = text.depth(start) > 0 and not header
        address = _address(written, constants)
        declaration = text.code[start:match.start()] + ' ' + text.code[match.end():end]
        ending = text.code[end:end + 1]
        name = re.findall(r'([A-Za-z_]\w*)\s*(?:\[[^\]]*\]\s*)*$', declaration.strip())
        if match.group('bit') and name and ending == ';':
            # _Bool PA3 @PA_ODR:3;  one bit of a register (Cosmic)
            bit = match.group('bit').strip(': ')
            base = f'(*(volatile unsigned char *)0x{address:X})' if address is not None else written
            if _alone(text.code, start, end):
                spans.append((_first(text.code, start), end + 1, f'#define {name[0]} TF_BIT({base}, {bit})'))
                continue
        if ending != ';' or address is None or not name or inside_function or '(' in declaration:
            spans.append((match.start(), match.end(), ''))  # section names, initialised data, functions: placement does not matter here
            continue
        clean = STORAGE.sub('', re.sub(r'\s+', ' ', declaration)).strip()
        if re.search(r',', clean) or not re.search(r'\w\s+[\w\*]', clean):
            spans.append((match.start(), match.end(), ''))
            continue
        symbols.place(name[0], space, address)
        first = _first(text.code, start)
        spans.append((first, end, 'extern ' + clean))
    if spans:
        text.replace(spans)


def _first(code, start):
    while start < len(code) and code[start] in ' \t\r\n':
        start += 1
    return start


def _alone(code, start, end):
    """Is this statement the only code on its line? Only then can it become a #define."""
    first = _first(code, start)
    before = code[code.rfind('\n', 0, first) + 1:first]
    stop = code.find('\n', end)
    after = code[end + 1:stop if stop >= 0 else len(code)]
    return not before.strip() and not after.strip() and '\n' not in code[first:end]


def _registers_8051(text, symbols, sfr):
    """sfr / sfr16 / sbit (Keil C51) and __sfr __at / __sbit __at (SDCC)."""
    for match in re.finditer(r'\b(?:sfr|__sfr|sfr8)\s+([A-Za-z_]\w*)\s*=\s*(0[xX][0-9A-Fa-f]+)', text.code):
        sfr[match.group(1)] = number(match.group(2))
    for match in re.finditer(r'\b__sfr\s+__at\s*\(?\s*(0[xX][0-9A-Fa-f]+)\s*\)?\s*([A-Za-z_]\w*)', text.code):
        sfr[match.group(2)] = number(match.group(1))

    # DEFINE_SFR(P0, 0x80) where the macro body is `sfr Register = Address;`: written out, because the names must be known here.
    for macro in re.findall(r'#\s*define\s+(\w+)\(\s*(?:\w+)\s*,\s*(?:\w+)\s*\)\s*(?:\\\r?\n\s*)*sfr\s+\w+\s*=\s*\w+', text.code):
        text.sub(r'(?<!define )(?<!define\t)\b' + macro + r'\s*\(\s*(\w+)\s*,\s*(0[xX][0-9A-Fa-f]+)\s*\)\s*?;?', r'sfr \1 = \2;')

    def keil(match):
        kind, name, address = match.group(1), match.group(2), number(match.group(3))
        if address is None:
            return None
        symbols.place(name, 'sfr', address)
        return f'extern volatile unsigned {"short" if kind == "sfr16" else "long" if kind == "sfr32" else "char"} {name}'

    def sdcc(match):
        kind, address, name = match.group(1), number(match.group(2)), match.group(3)
        if address is None:
            return None
        if kind == '__sfr16':
            address &= 0xFF  # written as 0xHHLL: two byte registers, low byte first in memory
        elif kind == '__sfr32':
            address &= 0xFF
        symbols.place(name, 'sfr', address)
        return f'extern volatile unsigned {"short" if kind == "__sfr16" else "long" if kind == "__sfr32" else "char"} {name}'

    text.sub(r'\b(sfr16|sfr32|sfr)\s+([A-Za-z_]\w*)\s*=\s*(0[xX][0-9A-Fa-f]+|\d+)', keil)
    text.sub(r'\b(__sfr16|__sfr32|__sfr)\s+(?:volatile\s+)?__at\s*\(?\s*(0[xX][0-9A-Fa-f]+|\d+)\s*\)?\s*([A-Za-z_]\w*)', sdcc)

    def bit(name, base, index):
        value = number(base)
        if index is None:
            if value is None:
                return None
            base, index = value & 0xF8, str(value & 7)  # a bit address names the register and the bit together
            return f'#define {name} TF_BIT(tf_sfr[0x{base:02X}], {index})' if value >= 0x80 else f'#define {name} TF_BIT(tf_low_memory[0x{0x20 + (value >> 3):02X}], {index})'
        if value is not None:
            return f'#define {name} TF_BIT(tf_sfr[0x{value:02X}], {index})'
        wide = index.isdigit() and int(index) > 7
        return f'#define {name} {"TF_BIT16" if wide else "TF_BIT"}({base}, {index})'

    spans, extra = [], []
    pattern = r'\b(?:extern\s+)?(?:sbit\s+(?P<n1>[A-Za-z_]\w*)\s*=\s*(?P<b1>[^;^]+?)\s*(?:\^\s*(?P<i1>\w+)\s*)?|' \
              r'__sbit\s+(?:volatile\s+)?__at\s*\(?\s*(?P<b2>[^();]+?)\s*\)?\s+(?P<n2>[A-Za-z_]\w*)\s*)\s*;'
    for match in re.finditer(pattern, text.code):
        name = match.group('n1') or match.group('n2')
        base = (match.group('b1') or match.group('b2')).strip()
        define = bit(name, base, match.group('i1'))
        if define is None:
            plus = re.fullmatch(r'(0[xX][0-9A-Fa-f]+)\s*\+\s*(\d)', base)
            define = f'#define {name} TF_BIT(tf_sfr[{plus.group(1)}], {plus.group(2)})' if plus else None
        if define is None:
            continue
        if _alone(text.code, match.start(), match.end() - 1):
            spans.append((match.start(), match.end(), define))
        else:
            extra.append(define)
            spans.append((match.start(), match.end(), ''))
    # sbit LED;  extern bit declared elsewhere
    if spans:
        text.replace(spans)
    text.sub(r'\bextern\s+sbit\s+', 'extern _Bool ')
    text.sub(r'\b__s?bit\b(?!\s*\()', '_Bool')
    return extra


def _numbered_bits(text):
    """P1.3 = 1;  (CA78K0R, Keil C166, TASKING): bit 3 of the register P1."""
    text.sub(r'(?<![\w.)\]])([A-Z][A-Z0-9_]*[A-Z0-9])\.([0-7])(?![\w.])(?=\s*(?:[=!&|^)?;,<>+\-*]|$))',
             lambda m: None if _in_directive(text.code, m.start()) else f'TF_BIT({m.group(1)}, {m.group(2)})')


def _in_directive(code, position):
    """In #if, #include, #pragma, #error ... (but not in the body of a #define, which is code)."""
    line = code[code.rfind('\n', 0, position) + 1:position].lstrip()
    return line.startswith('#') and not re.match(r'#\s*define\b', line)


# ---------------------------------------------------------------- words that only some compilers reserve

QUALIFIERS = {
    'c51': ('code', 'data', 'idata', 'xdata', 'pdata', 'bdata', 'far', 'near', 'reentrant', 'small', 'compact', 'large', 'hdata', 'huge', 'edata', 'ebdata'),
    'c166': ('near', 'idata', 'bdata', 'sdata', 'far', 'huge', 'xhuge', 'reentrant'),
    'xc8': ('near', 'far', 'persistent', 'eeprom', 'rom', 'ram', 'bank1', 'bank2', 'bank3', 'overlay'),
    'ca78k0r': ('sreg', 'saddr', 'callt', 'callf', 'noauto', 'norec', 'near', 'far', '__callt', '__directmap'),
    'codewarrior-s08': ('near', 'far', 'tiny', '__near', '__far'),
    'cosmic': ('space',),
    'ccs': ('rom', 'ram'),
}
BIT_TYPE = ('c51', 'xc8', 'ca78k0r', 'c166')


def _qualifiers(text, dialect):
    """`unsigned char code table[]`, `char xdata *p`: the word is dropped when it qualifies something that follows, so a
    variable that merely has the same name (`uint8_t data;`) is left alone."""
    words = QUALIFIERS.get(dialect, ())
    if words:
        pattern = r'(?<![.\w>#])(?<!->)\b(?:' + '|'.join(sorted(map(re.escape, words), key=len, reverse=True)) + r')\b(?=\s*(?:\*|[A-Za-z_]))'
        for _ in range(3):  # `far rom const`, `code *code`
            before = text.text
            text.sub(pattern, lambda m: None if _names_macro(text.code, m) else '')
            if text.text == before:
                break
        # cast to a qualified pointer: (char code *) and (unsigned char xdata)
        text.sub(r'(?<=[\w\s\*])\b(?:' + '|'.join(map(re.escape, words)) + r')\b(?=\s*\*?\s*\))(?<=\w)', lambda m: None if _names_macro(text.code, m) or not re.search(r'\b(?:char|int|long|short|unsigned|signed|void|float|uint\w*|int\w*|u8|u16|u32|BYTE|WORD)\s*$', text.code[max(0, m.start() - 24):m.start()]) else '')
    if dialect in BIT_TYPE and not re.search(r'(?:typedef[^;]*\bbit\s*;|#\s*define\s+bit\b)', text.code):
        text.sub(r'(?<![.\w>])\bbit\b(?=\s+[A-Za-z_]\w*\s*[;=,()\[])', lambda m: None if _names_macro(text.code, m) else '_Bool')
        text.sub(r'(?<=[(,])\s*\bbit\b(?=\s*[,)])', '_Bool')


def _names_macro(code, match):
    """`#define code`, `#ifdef data`: the word itself is being defined or tested."""
    line = code[code.rfind('\n', 0, match.start()) + 1:match.start()]
    return bool(re.match(r'\s*#\s*(?:define|undef|ifdef|ifndef)\s*$', line) or re.match(r'\s*#\s*(?:if|elif|include|pragma|error|warning|line)\b', line))


def _ccs(text):
    """CCS C puts chip settings in preprocessor lines GCC does not know."""
    def register(match):
        kind, name, value = match.group(1).lower(), match.group(2), match.group(3).strip()
        if kind in ('byte', 'word'):
            address = number(value)
            size = 'char' if kind == 'byte' else 'short'
            return f'#define {name} (*(volatile unsigned {size} *){value})' if address is not None else f'#define {name} ({value})'
        base, _, index = value.rpartition('.')
        if base and index.isdigit():
            base = f'(*(volatile unsigned char *){base})' if number(base) is not None else base
            return f'#define {name} TF_BIT({base}, {index})'
        return None
    text.sub(r'^[ \t]*#[ \t]*(byte|word|bit)[ \t]+(\w+)[ \t]*=[ \t]*([^\r\n/]+)', register, re.M | re.I)
    text.sub(r'^[ \t]*#[ \t]*(?:use|fuses|device|int_\w+|priority|org|rom|id|locate|reserve|separate|inline|list|nolist|opt|case|type|zero_ram|build|task|module|serialize|ignore_warnings|fill_rom|import|export)\b[^\r\n]*', '', re.M | re.I)


# ---------------------------------------------------------------- include lines written on Windows

class Includes:
    """Repairs #include "..\\Inc\\Main.h": Linux needs forward slashes and the exact letter case of the file."""

    def __init__(self, files):
        self.exact = set(files)
        self.answers = {}
        self.lower = {}
        self.names = {}
        for f in files:
            if f.lower().endswith(HEADER + SOURCE):
                self.lower.setdefault(f.lower(), f)
                self.names.setdefault(PurePosixPath(f).name.lower(), []).append(f)

    def fix(self, path, text):
        folder = PurePosixPath(path).parent

        def repair(match):
            head, opening, written, closing = match.groups()
            key = (str(folder), written)
            if key not in self.answers:
                target = re.sub(r'/{2,}', '/', written.strip().replace('\\', '/'))
                if not self._found(folder, target):
                    target = self._right_case(folder, target) or target
                self.answers[key] = target
            target = self.answers[key]
            return head + opening + target + closing if target != written else match.group()

        return re.sub(r'(#[ \t]*include[ \t]*)([<"])([^>"\r\n]+)([>"])', repair, text) if 'include' in text else text

    def _join(self, folder, target):
        parts = [p for p in str(folder).split('/') if p not in ('', '.')]
        for part in target.split('/'):
            if part == '..':
                if not parts:
                    return None
                parts.pop()
            elif part not in ('', '.'):
                parts.append(part)
        return '/'.join(parts)

    def _found(self, folder, target):
        joined = self._join(folder, target)
        name = PurePosixPath(target).name
        return joined in self.exact or any(PurePosixPath(f).name == name and (f == target or f.endswith('/' + target.lstrip('./')))
                                           for f in self.names.get(name.lower(), []))

    def _right_case(self, folder, target):
        joined = self._join(folder, target)
        if joined and joined.lower() in self.lower:
            real = self.lower[joined.lower()]
            tail = [p for p in target.split('/') if p not in ('.', '')]
            named = [p for p in tail if p != '..']
            return '/'.join(tail[:len(tail) - len(named)] + real.split('/')[-len(named):]) if named else None
        wanted = target.lower().lstrip('./')
        for candidate in self.names.get(PurePosixPath(target).name.lower(), []):
            if candidate.lower() == wanted or candidate.lower().endswith('/' + wanted):
                count = len([p for p in wanted.split('/') if p])
                return '/'.join(candidate.split('/')[-count:])
        return None


# ---------------------------------------------------------------- choosing the dialect

EVIDENCE = (
    ('c51', r'\bsbit\s+\w+\s*=|\bsfr(?:16)?\s+\w+\s*=\s*0x|\)\s*interrupt\s+\w+|\b(?:unsigned\s+char|uchar|char|int)\s+(?:code|xdata|idata|pdata|bdata)\b|#\s*include\s*[<"](?:reg5\d|at89|intrins|absacc|stc\w*)\w*\.h[>"]', 3),
    ('sdcc', r'\b__(?:sfr|sbit)\s+__at\b|\)\s*__interrupt\s*\(|\b__(?:xdata|idata|code|pdata)\b|\b__endasm\b|\b_endasm\b|#\s*if(?:def)?\s+(?:defined\s*\(?\s*)?(?:__)?SDCC\b', 1),
    ('cosmic', r'@(?:far|near|tiny|interrupt|svlreg|eeprom)\b|\b_asm\s*\(\s*"', 3),
    ('iar', r'#\s*pragma\s+vector\s*=|\b__no_init\b|\b__monitor\b|#\s*include\s*[<"](?:io430\w*|iostm8\w*|ior5f\w*)\.h[>"]', 2),
    ('ccrl', r'#\s*pragma\s+interrupt\s+\w+\s*\(\s*vect\s*=|\b__saddr\b|\b__sectop\b|__CCRL__|\b__near\s+\w+\s+r_\w+|\bvoid\s+__near\b', 3),
    ('ca78k0r', r'#\s*pragma\s+(?:sfr|EI|DI|NOP|HALT|STOP)\b|#\s*pragma\s+interrupt\s+INT\w+\s+\w+|\bsreg\s+\w+|__CA78K0R?__', 3),
    ('ccrx', r'#\s*pragma\s+interrupt\s*\(?\s*\w+\s*\(\s*(?:vect\s*=\s*(?:VECT|\d)|enable|save)|\b__evenaccess\b|#\s*include\s*[<"]machine\.h[>"]|__CCRX__|\bsetpsw_i\s*\(', 3),
    ('xc8', r'#\s*include\s*[<"](?:xc|htc|pic|pic1\w+|pic18\w*|p1[0268]\w+)\.h[>"]|\bvoid\s+(?:__)?interrupt\s*(?:\(\s*\w*\s*\)|low_priority|high_priority)?\s*\w+\s*\(|\b__CONFIG\s*\(|\bTRIS[A-J]bits\b|\b__XC8\b', 2),
    ('xc16', r'#\s*include\s*[<"]p(?:24|30|33)\w*\.h[>"]|\b_(?:ISR|ISRFAST)\b|\bno_auto_psv\b|__(?:XC16|C30|dsPIC\w+|PIC24\w+)__', 3),
    ('ccs', r'^[ \t]*#\s*(?:use\s+\w+|fuses\s+|int_\w+)', 4),
    ('ti-430', r'#\s*include\s*[<"]msp430\w*\.h[>"]|\b__bis_SR_register\b|\b_BIS_SR\b|\bLPM[0-4]\b|\bWDTPW\b', 2),
    ('ti-c2000', r'\bEALLOW\s*;|\bEDIS\s*;|\bcregister\b|#\s*include\s*[<"](?:DSP28|F28|DSP2833x)\w+\.h[>"]|\binterrupt\s+void\s+\w+_isr\b', 3),
    ('codewarrior-s08', r'\bVectorNumber_\w+|\b__RESET_WATCHDOG\s*\(|#\s*include\s*[<"](?:derivative|hidef)\.h[>"]|\bEnableInterrupts\s*;|#\s*pragma\s+CODE_SEG\b', 3),
    ('holtek', r'#\s*include\s*[<"]HT\d+\w+\.h[>"]|\bGCC_(?:CLRWDT|NOP|DI|EI)\b|\bDEFINE_ISR\s*\(|\b_(?:pa|pb|pc|wdtc|emi)\d*\s*=', 3),
    ('armcc', r'\b__asm\s+(?:void|int|unsigned|uint32_t)\s+\w+\s*\(|\b__irq\b|\b__align\s*\(|\b__CC_ARM\b|\b__value_in_regs\b', 1),
)

# Plain words that must be present before the pattern of the same name is tried.
EVIDENCE_WORDS = {
    'c51': ('sbit', 'sfr', 'interrupt', 'xdata', 'idata', 'pdata', 'code', 'reg5', 'at89', 'intrins', 'absacc', 'stc'), 'sdcc': ('__sfr', '__sbit', '__interrupt', '__xdata', '__idata', '__code', '__pdata', 'endasm', 'sdcc'),
    'cosmic': ('@far', '@near', '@tiny', '@interrupt', '@svlreg', '@eeprom', '_asm'), 'iar': ('vector', '__no_init', '__monitor', 'io430', 'iostm8', 'ior5f'),
    'ccrl': ('interrupt', '__saddr', '__sectop', '__ccrl__', '__near'), 'ca78k0r': ('#pragma', 'sreg', '__ca78k', '# pragma'), 'ccrx': ('interrupt', '__evenaccess', 'machine.h', '__ccrx__', 'setpsw_i'),
    'xc8': ('xc.h', 'htc.h', 'pic', 'p1', 'interrupt', '__config', 'tris', '__xc8'), 'xc16': ('p24', 'p30', 'p33', '_isr', 'no_auto_psv', 'xc16', 'c30', 'dspic'), 'ccs': ('#',),
    'ti-430': ('msp430', '_sr', 'lpm', 'wdtpw'), 'ti-c2000': ('eallow', 'edis', 'cregister', 'dsp28', 'f28', '_isr'), 'codewarrior-s08': ('vectornumber_', '__reset_watchdog', 'derivative', 'hidef', 'enableinterrupts', 'code_seg'),
    'holtek': ('ht', 'gcc_', 'define_isr', '_pa', '_pb', '_pc', '_wdtc', '_emi'), 'armcc': ('__asm', '__irq', '__align', '__cc_arm', '__value_in_regs'),
}

FAMILY_OF = {'cosmic': 'stm8', 'c51': 'mcs51', 'ccrl': 'rl78', 'ca78k0r': 'rl78', 'ccrx': 'rx', 'xc8': 'pic', 'xc16': 'pic', 'ccs': 'pic', 'ti-430': 'msp430',
             'ti-c2000': 'c2000', 'codewarrior-s08': 's08', 'holtek': 'holtek', 'armcc': 'cortex-m'}


def detect(texts, compiler=''):
    """The vendor compiler the code was written for ('' for plain or GCC code). The IDE project's own answer comes first."""
    named = {'iar-stm8': 'iar', 'iar-rl78': 'iar', 'iar-430': 'iar', 'iar-8051': 'iar', 'iar-avr': 'iar', 'iar-arm': 'iar', 'iar-rx': 'iar', 'iar-78k': 'iar',
             'c251': 'c51', 'raisonance': 'c51', 'armclang': ''}
    if compiler in named:
        return named[compiler]
    if compiler and any(compiler == name for name, _, _ in EVIDENCE):
        return compiler
    scores = {}
    budget = 3_000_000  # characters; the evidence shows up early, and vendor register headers say nothing about the compiler
    for text in sorted(texts, key=len):
        budget -= len(text)
        ranked = sorted(scores.values(), reverse=True) + [0, 0]
        if budget < 0 or ranked[0] >= 60 and ranked[0] >= 4 * ranked[1]:
            break
        low, code = text.lower(), None
        for name, pattern, weight in EVIDENCE:
            if not any(word in low for word in EVIDENCE_WORDS[name]):
                continue
            if code is None:
                # Header names sit inside quotes, which blanking removes, so include lines are looked at as written.
                code = blank(text) + '\n' + '\n'.join(re.findall(r'#[ \t]*include[^\r\n]*', text))
            hits = len(re.findall(pattern, code, re.M))
            if hits:
                scores[name] = scores.get(name, 0) + weight * min(hits, 20)
    if not scores:
        return ''
    best = max(scores, key=lambda k: scores[k])
    return best if scores[best] >= 3 else ''


# ---------------------------------------------------------------- the whole rewrite

# Whether a file needs any work is decided from the few words that can start a rewrite, looked up as plain text. Vendor
# headers run to tens of megabytes, and their comments are full of "interrupt" and "@brief".
_AT = re.compile(r'@\s*(?:(?:far|near|tiny|interrupt|svlreg|nosvf|nostack|stack|eeprom|inline|dir|packed)\b|[0(\"A-Z_1-9])')
_INTERRUPT = re.compile(r'(?:\)\s*|\bvoid\s+|\bstatic\s+|^\s*)(?:__)?interrupt\b(?!\s*(?:is|flag|enable|handler|source|mode|request|line|vector)\b)|\binterrupt\s+(?:void|\d|VectorNumber|low_|high_)|'
                        r'__interrupt|__attribute[^;{]*interrupt|pragma[ \t]+(?:rtos_)?interrupt', re.M)
_ASM = re.compile(r'#\s*(?:pragma\s+)?asm\b|_asm\b|endasm|\basm\s*\{|\basm\s+(?!volatile|__volatile|goto|inline|__inline)[a-z]|register\b[^;{}()=]*asm\s*\(|inline_asm', re.I)
_NUMBERED = re.compile(r'\.[0-7](?<=[A-Z0-9_]\.[0-7])(?![\w.])(?=\s*[=!&|^)?;,])(?<![\s(,=][0-9]\.[0-7])')
_WORDS = ('sbit ', 'sbit\t', 'sfr ', 'sfr\t', 'sfr16', 'sfr32', '__at(', '__at ', '__at\t', ' _at_ ', ' reentrant', '__using', '__naked', '__critical', '__sdcccall', '__bit ', '__packed')


def _windows(text, word, before=80, after=60):
    position = text.find(word)
    while position >= 0:
        yield text[max(0, position - before):position + after]
        position = text.find(word, position + len(word))


# typedef unsigned long uint32_t;  the PC has these names already, sometimes behind another basic type of the same size.
_OWN_INTS = re.compile(r'\btypedef\s+(?:(?:unsigned|signed|char|short|int|long|__\w+|u?int(?:8|16|32|64)_t)\s+)+(?:u?int(?:8|16|32|64)_t|u?intptr_t)[ \t]*;')


def _worth(text, dialect):
    if 'typedef' in text and _OWN_INTS.search(text):
        return True
    if '@' in text and _AT.search(text):
        return True
    if '\\ //' in text or '\\\t//' in text or any(word in text for word in _WORDS):
        return True
    if any(_INTERRUPT.search(window) for window in _windows(text, 'interrupt')):
        return True
    if '__attribute' in text and any(re.search(r'__attribute[^;{]*\b_*(?:naked|signal|isr|IRQ|exception)', window) for word in ('naked', 'signal', 'isr', 'IRQ', 'exception')
                                     for window in _windows(text, word)):
        return True
    if any(_ASM.search(window) for word in ('asm', 'ASM') for window in _windows(text, word, 60, 30)):
        return True
    if dialect == 'ccs' and '#' in text:
        return True
    if dialect in ('ca78k0r', 'ccrl', 'iar', 'c166') and _NUMBERED.search(text):
        return True
    words = QUALIFIERS.get(dialect, ()) + (('bit',) if dialect in BIT_TYPE else ())
    return any(word in text for word in words)


def constants(texts):
    """#define NAME 0x5000: numbers that placement addresses may refer to."""
    found = {}
    for text in texts:
        for name, value in re.findall(r'^[ \t]*#[ \t]*define[ \t]+([A-Za-z_]\w*)[ \t]+\(?(0[xX][0-9A-Fa-f]+|\d+)[uUlL]*\)?[ \t]*(?:/[/*]|\r?$)', text, re.M):
            found.setdefault(name, int(value, 16) if value[:2].lower() == '0x' else int(value))
    return found


def normalize(source, dialect='', header=False, symbols=None, known=None, sfr=None):
    """The same source in C that GCC accepts, line for line. `symbols` collects names with a fixed address."""
    if not _worth(source, dialect):
        return source
    symbols = symbols if symbols is not None else Symbols()
    sfr = sfr if sfr is not None else dict(SFR_8051)
    text = _Text(source)
    if dialect == 'ccs':
        _ccs(text)
    text.sub(_OWN_INTS.pattern, '')
    text.sub(r'\\(?=[ \t]+\r?$)', ' ')  # `180, \ // 200 C`: a continuation sign before a comment, ignored by SDCC
    if 'inline_asm' in text.code:
        _assembly_functions(text)
    if re.search(r'asm\b', text.code, re.I):
        _assembly(text)
    if ('sfr' in text.code or 'bit' in text.code) and (dialect in ('c51', 'sdcc') or re.search(r'\bsbit\s+\w+\s*=|\b__s(?:fr|bit)\w*\s+__at\b', text.code)):
        extra = _registers_8051(text, symbols, sfr)
        if extra:
            # Several bits declared on one line: a #define needs a line of its own, so they go to the shared list.
            symbols.placed.setdefault('#defines', []).extend(extra)
    if '__packed' in text.code:
        # In front of struct GCC would ignore it, and the layout would be wrong.
        text.sub(r'\b__packed\s+(struct|union)\b', r'\1 __attribute__((packed))')
    text.sub(r'@(?:far|near|tiny|interrupt|svlreg|nosvf|nostack|stack|eeprom|inline|dir|builtin|packed|callee|nostackframe|asm)\b[ \t]*', '')
    if re.search(r'interrupt|reentrant|\bcompact\b|\blarge\b|\bsmall\b|__naked|__critical|\bsignal\b|\bnaked\b|\bisr\b|\bIRQ\b', text.code):
        _interrupts(text)
    if '@' in text.code or re.search(r'\b__at\b|\b_at_\b|\bat\s+0x\w+\s+(?:hreg|sfr)\b', text.code):
        _placed(text, symbols, known or {}, 'low', header)
    if dialect in ('ca78k0r', 'ccrl', 'iar', 'c166', '') and re.search(r'\b[A-Z][A-Z0-9_]*\.[0-7]\b', text.code):
        if dialect != '' or re.search(r'#\s*pragma\s+sfr\b', text.code, re.I):
            _numbered_bits(text)
    _qualifiers(text, dialect)
    return text.text


# Files with one of these words are read closely when working out which compiler a project is for.
_HINTS = ('sbit', 'sfr', 'interrupt', 'endasm', '_asm', '@far', '@near', '@interrupt', '__no_init', '__monitor', '__saddr', '__evenaccess', '__sectop', '__csmc__',
          '__icc', 'sdcc', '__ccr', '__ca78k', 'setpsw_i', '__config', 'tris', 'no_auto_psv', '_isr', 'msp430', '_sr_register', 'wdtpw', 'eallow', 'cregister', 'vectornumber_',
          '__reset_watchdog', 'gcc_clrwdt', 'define_isr', '__irq', '__align', '#fuses', '#use', 'xc.h', 'htc.h', 'pic.h', 'reg51', 'reg52', 'at89', 'stc1', 'intrins', 'absacc',
          'iostm8', 'machine.h', 'derivative.h', 'dsp28', 'f28', 'pragma sfr', 'xdata', 'idata')


def convert(files, read_text, compiler='', skip=lambda path: False):
    """Rewrites a whole project. files: repository paths; read_text(path) returns text decoded as latin-1 (every byte survives).
    `skip` names library code, which is rewritten but does not decide the dialect. Returns {path: new text} for the files that
    change, the fixed addresses, the dialect and extra definitions. Files are read one at a time: vendor code can be huge."""
    code = [f for f in files if f.lower().endswith(SOURCE + HEADER)]
    includes = Includes(files)
    changed, samples, vendor_samples, todo, readable = {}, [], [], [], []
    for path in code:
        text = read_text(path)
        if text is None:
            continue
        readable.append(path)
        fixed = includes.fix(path, text)
        if fixed != text:
            changed[path] = fixed
        if _worth(text, ''):
            todo.append(path)
        bucket = vendor_samples if skip(path) else samples
        if len(bucket) < 400:
            low = text[:200_000].lower()
            if any(word in low for word in _HINTS):
                bucket.append(text[:120_000])
    dialect = detect(samples or vendor_samples, compiler)
    if dialect in QUALIFIERS or dialect in ('ccrl', 'iar', 'ccs'):
        todo = [path for path in readable if path in set(todo) or _worth(read_text(path) or '', dialect)]  # words only this compiler reserves
    # Addresses may be written as names; the table of names is built only when something is placed by name.
    by_name = re.compile(r'(?:@|\b__at\b\s*\(?|\b_at_\b)\s*\(?\s*[A-Z_]\w+')
    named = bool(dialect) and any(by_name.search(blank(sample)) for sample in samples if '@' in sample or '_at' in sample)
    known = constants(read_text(path) or '' for path in readable) if named else {}
    symbols, sfr = Symbols(), dict(SFR_8051)
    # Headers first: they name the registers that the sources use.
    for path in sorted(todo, key=lambda p: (not p.lower().endswith(HEADER), p)):
        original = changed.get(path) or read_text(path)
        new = normalize(original, dialect, path.lower().endswith(HEADER), symbols, known, sfr)
        if new != original and new.count('\n') == original.count('\n'):  # never move a line: otherwise keep the original wording
            changed[path] = new
    defines = symbols.placed.pop('#defines', [])
    return changed, symbols.placed, dialect, defines


# ---------------------------------------------------------------- words of each compiler, for the header every file sees first

# What the vendor's compiler defines by itself; firmware asks for it with #ifdef.
PREDEFINED = {
    'c51': '__C51__=960 __CX51__=960', 'sdcc': 'SDCC=420 __SDCC=1 __SDCC_VERSION_MAJOR=4', 'cosmic': '__CSMC__=1', 'ccrl': '__CCRL__=1 __RL78__=1', 'ca78k0r': '__K0R__=1 __CA78K0R__=1 __78K0R__=1',
    'ccrx': '__CCRX__=1 __RX=1 __RENESAS__=1', 'xc8': '__XC8=1 __XC8__=1 __XC=1 __PICC__=1', 'xc16': '__XC16__=1 __XC16=1 __C30__=1 __XC__=1', 'ti-430': '__TI_COMPILER_VERSION__=20012000 __MSP430__=1',
    'ti-c2000': '__TMS320C2000__=1 __TMS320C28XX__=1 __TI_COMPILER_VERSION__=20012000 _LARGE_MODEL=1', 'codewarrior-s08': '__MWERKS__=1 __HC08__=1 __HCS08__=1', 'holtek': '__HOLTEK__=1 __HTK__=1',
    'c166': '__C166__=1',
}
IAR_PREDEFINED = {'stm8': '__ICCSTM8__=1', 'rl78': '__ICCRL78__=1', 'msp430': '__ICC430__=1', 'mcs51': '__ICC8051__=1', 'avr': '__ICCAVR__=1', 'rx': '__ICCRX__=1'}

_EMPTY = {
    'iar': '__no_init __root __ramfunc __monitor __nested __task __arm __thumb __irq __fiq __near __far __huge __tiny __near_func __far_func __version_1 __version_2 __version_3 __intrinsic __eeprom '
           '__flash __farflash __generic __sfr __saddr __stackless __data __code __xdata __idata __pdata __bdata __data16 __data20 __regvar __callt __nearfunc',
    'c51': '', 'c166': '',
    'sdcc': '__code __data __idata __xdata __pdata __near __far __reentrant __naked __critical __banked __nonbanked __smallc __raisonance __iar __cosmic __wparam __overlay',
    'cosmic': '', 'ccrl': '__near __far __saddr __callt __sreg', 'ca78k0r': '__near __far __saddr __callt __callf __sreg __leaf __pascal __directmap', 'ccrx': '__evenaccess __near __far _near _far',
    'xc8': '__persistent __near __far __eeprom __ram __rom __reentrant __nonreentrant __compiled __software __hybrid __interrupt_handler', 'xc16': '__prog__ __psv__ __eds__ __pmp__ __eeprom__ _PERSISTENT _ISR _ISRFAST _NEAR _DMA __near__ __far__',
    'ccs': '__far', 'ti-430': '__data16 __data20 __near __far', 'ti-c2000': 'cregister ioport __cregister __byte_peripheral', 'codewarrior-s08': '__near __far __FAR __NEAR __SEG', 'holtek': '__rambank', 'armcc': '__irq __value_in_regs __softfp __writeonly',
}
_CALLS = {
    'iar': '__swi(x)', 'sdcc': '__preserves_regs(...) __z88dk_params_offset(x)', 'xc8': '__CONFIG(...) __PROG_CONFIG(...) __IDLOC(...) __EEPROM_DATA(...) __bank(x) __section(x) __deprecated_msg(x)',
    'xc16': '_FOSCSEL(x) _FOSC(x) _FWDT(x) _FPOR(x) _FGS(x) _FICD(x) _FBS(x) _FBORPOR(x) _CONFIG1(x) _CONFIG2(x) _CONFIG3(x) _CONFIG4(x) _FSS(x)', 'armcc': '__svc(x) __swi(x) __smc(x) __global_reg(x)',
}
_VALUES = {
    'ccrl': '__sectop(x)=0 __secend(x)=0', 'ca78k0r': '__boolean=_Bool boolean=_Bool', 'ccrx': '__sectop(x)=0 __secend(x)=0 __secsize(x)=0', 'ti-430': '__even_in_range(x,n)=(x) _even_in_range(x,n)=(x)',
    'iar': '__even_in_range(x,n)=(x) __noreturn=__attribute__((noreturn)) __weak=__attribute__((weak))',
    'armcc': '__align(n)=__attribute__((aligned(n))) __forceinline=inline __int64=long~long __pure=__attribute__((const))',
}
_ROTATE = '''static inline unsigned char _crol_(unsigned char v, unsigned char n) { n &= 7; return (unsigned char)(n ? (v << n) | (v >> (8 - n)) : v); }
static inline unsigned char _cror_(unsigned char v, unsigned char n) { n &= 7; return (unsigned char)(n ? (v >> n) | (v << (8 - n)) : v); }
static inline unsigned short _irol_(unsigned short v, unsigned char n) { n &= 15; return (unsigned short)(n ? (v << n) | (v >> (16 - n)) : v); }
static inline unsigned short _iror_(unsigned short v, unsigned char n) { n &= 15; return (unsigned short)(n ? (v >> n) | (v << (16 - n)) : v); }
'''


def prelude(dialect, family, chip=''):
    """The header every file of the project sees first: words of the vendor's compiler that mean nothing on a PC, and the names
    that compiler defines by itself. '' when the project needs none."""
    lines = []
    predefined = IAR_PREDEFINED.get(family, '') + (' __IAR_SYSTEMS_ICC__=8' if family != 'cortex-m' else '') if dialect == 'iar' else PREDEFINED.get(dialect, '')
    if dialect == 'sdcc':
        predefined += {'mcs51': ' __SDCC_mcs51=1', 'stm8': ' __SDCC_stm8=1'}.get(family, '')
    for item in predefined.split():
        name, _, value = item.partition('=')
        lines.append(f'#ifndef {name}\n#define {name} {value}\n#endif')
    for name in _EMPTY.get(dialect, '').split():
        lines.append(f'#ifndef {name}\n#define {name}\n#endif')
    for call in _CALLS.get(dialect, '').split():
        lines.append(f'#ifndef {call.split("(")[0]}\n#define {call}\n#endif')
    for item in _VALUES.get(dialect, '').split():
        name, _, value = item.partition('=')
        lines.append(f'#ifndef {name.split("(")[0]}\n#define {name} {value.replace("~", " ")}\n#endif')
    # The chip as the compiler announces it: _16F877A (XC8), __MSP430G2553__ (TI), STM8S103F3 ...
    chip = re.sub(r'\W', '', chip)
    if dialect == 'xc8' and re.match(r'PIC\d', chip, re.I):
        lines.append(f'#define _{chip[3:].upper()} 1')
        lines.append('#define _PIC18 1' if chip[3:5] == '18' else '#define _PIC14 1')
    elif dialect == 'xc16' and chip:
        core = re.sub(r'^(?:ds)?PIC', '', chip, flags=re.I)
        lines.append(f'#define __{"dsPIC" if chip.lower().startswith("ds") or core.startswith("3") else "PIC"}{core}__ 1')
    elif family == 'msp430' and re.match(r'MSP430', chip, re.I):
        lines.append(f'#ifndef __{chip.upper()}__\n#define __{chip.upper()}__ 1\n#endif')
    if family == 'stm8':
        lines += ['#define INTERRUPT_HANDLER(name, vector) void name(void)', '#define INTERRUPT_HANDLER_TRAP(name) void name(void)']
    if dialect == 'c51':
        lines.append(_ROTATE.rstrip())
    if not lines:
        return ''
    return '/* Tracefold: words of the compiler this firmware was written for, as a PC compiler needs them. */\n#ifndef TF_DIALECT_H\n#define TF_DIALECT_H\n' + '\n'.join(lines) + '\n#endif\n'
