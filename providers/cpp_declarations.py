"""Declares the chip and SDK names a firmware file uses when the vendor's headers are not in the project.

Register names (`PORTB`, `INTCONbits.T0IF`, `GPIOA->ODR`), driver types and constants normally come from headers inside the
vendor's IDE. Without them the file does not compile. The compiler says which names are unknown, and the code itself shows what
each one is: something assigned and tested is a register, `X->Y` is a group of registers, `X(...)` is a function, a word alone in
a call is a constant. This module turns the compiler's messages into plain C declarations, round by round, until the file builds.

Registers are ordinary memory, so tests can set and read them. The numbers given to unknown constants are made up (they are
different from each other), which is said in the header that is written.

Standard library only: it runs inside the container.
"""
import re

QUOTE = "[\u2018'`]([^\u2019'`]+)[\u2019']"

KEYWORDS = {'auto', 'break', 'case', 'char', 'const', 'continue', 'default', 'do', 'double', 'else', 'enum', 'extern', 'float', 'for', 'goto', 'if', 'inline',
            'int', 'long', 'register', 'restrict', 'return', 'short', 'signed', 'sizeof', 'static', 'struct', 'switch', 'typedef', 'union', 'unsigned', 'void',
            'volatile', 'while', '_Bool', 'bool', 'true', 'false', 'class', 'public', 'private', 'protected', 'template', 'typename', 'namespace', 'using', 'new',
            'delete', 'this', 'operator', 'virtual', '__attribute__', '__extension__', '__inline', '__inline__', '__restrict', '__volatile__', '__asm__', 'asm'}

# How wide a register is when nothing else says so.
REGISTER = {'mcs51': 'uint8_t', 'pic': 'uint8_t', 'stm8': 'uint8_t', 's08': 'uint8_t', 'avr': 'uint8_t', 'holtek': 'uint8_t', 'rl78': 'uint8_t',
            'msp430': 'uint16_t', 'c2000': 'uint16_t'}

# Type names firmware uses everywhere, by the header of some compiler or project.
TYPES = {}
for _ctype, _names in {
    'uint8_t': 'u8 U8 uint8 UINT8 Uint8 UInt8 INT8U BYTE byte Byte uchar UCHAR uint8_T uint_least8_t UBYTE tU08 uint8_least UCHAR8 u_char',
    'int8_t': 's8 S8 i8 I8 int8 INT8 Int8 INT8S sint8 SINT8 CHAR8 schar SCHAR int8_T',
    'uint16_t': 'u16 U16 uint16 UINT16 Uint16 UInt16 INT16U WORD word Word ushort USHORT uint16_T UWORD tU16 MD_STATUS',
    'int16_t': 's16 S16 i16 I16 int16 INT16 Int16 INT16S sint16 SINT16 int16_T SWORD',
    'uint32_t': 'u32 U32 uint32 UINT32 Uint32 UInt32 INT32U DWORD dword ulong ULONG uint32_T ULWORD tU32',
    'int32_t': 's32 S32 i32 I32 int32 INT32 Int32 INT32S sint32 SINT32 int32_T slong _iq _q15 q31_t',
    'uint64_t': 'u64 U64 uint64 UINT64 Uint64 UInt64 ulonglong', 'int64_t': 's64 S64 i64 I64 int64 INT64 Int64',
    'int16_t ': 'q15_t', 'int8_t ': 'q7_t',
    'volatile uint8_t': 'vu8 __u8 vuint8 VUINT8', 'volatile uint16_t': 'vu16 vuint16 VUINT16', 'volatile uint32_t': 'vu32 vuint32 VUINT32',
    'const uint8_t': 'uc8', 'const uint16_t': 'uc16', 'const uint32_t': 'uc32',
    'float': 'float32_t float32 FLOAT32 FP32 f32 F32 real32_T FLOAT', 'double': 'float64_t float64 FLOAT64 FP64 f64 F64 real64_T real_T DOUBLE',
    '_Bool': 'BOOL Bool boolean BOOLEAN Boolean bool_t BOOL_T boolean_t boolean_T _BOOL tBOOL BIT', 'unsigned int': 'uint UINT Uint u_int', 'int': 'INT SINT',
    'char': 'CHAR char_t int8c',
}.items():
    for _name in _names.split():
        TYPES[_name] = _ctype.strip()

VALUES = {}
for _value, _names in {0: 'FALSE False LOW Low OFF Off DISABLE Disable DISABLED CLEAR Clear RESET Reset BitReset Bit_RESET NO SUCCESS OK Ok ok MD_OK HAL_OK ESP_OK pdFALSE E_OK NONE',
                       1: 'TRUE True HIGH High ON On ENABLE Enable ENABLED SET Set BitSet Bit_SET YES pdTRUE ERROR Error FAIL FAILURE MD_ERROR HAL_ERROR'}.items():
    for _name in _names.split():
        VALUES[_name] = _value

# Bit positions fixed by the 8051 core and by Microchip's mid-range and PIC18 interrupt register.
BITS_8051 = {'P0': 'P0_0 P0_1 P0_2 P0_3 P0_4 P0_5 P0_6 P0_7', 'TCON': 'IT0 IE0 IT1 IE1 TR0 TF0 TR1 TF1', 'P1': 'T2 T2EX', 'SCON': 'RI TI RB8 TB8 REN SM2 SM1 SM0',
             'IE': 'EX0 ET0 EX1 ET1 ES ET2 EC EA', 'P3': 'RXD TXD INT0 INT1 T0 T1 WR RD', 'IP': 'PX0 PT0 PX1 PT1 PS PT2', 'T2CON': 'CP_RL2 C_T2 TR2 EXEN2 TCLK RCLK EXF2 TF2',
             'PSW': 'P F1 OV RS0 RS1 F0 AC CY'}
SFR_8051 = {'P0': 0x80, 'SP': 0x81, 'DPL': 0x82, 'DPH': 0x83, 'PCON': 0x87, 'TCON': 0x88, 'TMOD': 0x89, 'TL0': 0x8A, 'TL1': 0x8B, 'TH0': 0x8C, 'TH1': 0x8D, 'P1': 0x90,
            'SCON': 0x98, 'SBUF': 0x99, 'P2': 0xA0, 'IE': 0xA8, 'P3': 0xB0, 'IP': 0xB8, 'T2CON': 0xC8, 'RCAP2L': 0xCA, 'RCAP2H': 0xCB, 'TL2': 0xCC, 'TH2': 0xCD,
            'PSW': 0xD0, 'ACC': 0xE0, 'B': 0xF0}
BIT_OF_8051 = {name: (register, index) for register, names in BITS_8051.items() for index, name in enumerate(names.split())}
INTCON = {'GIE': 7, 'GIEH': 7, 'PEIE': 6, 'GIEL': 6, 'TMR0IE': 5, 'T0IE': 5, 'INT0IE': 4, 'INTE': 4, 'INTIE': 4, 'RBIE': 3, 'IOCIE': 3, 'TMR0IF': 2, 'T0IF': 2,
          'INT0IF': 1, 'INTF': 1, 'INTIF': 1, 'RBIF': 0, 'IOCIF': 0}

WHOLE = {'BYTE', 'Byte', 'byte', 'WORD', 'Word', 'word', 'LONG', 'all', 'ALL', 'R', 'Reg', 'reg', 'REG', 'W', 'w', 'val', 'VAL', 'value', 'U8', 'U16', 'U32', 'u8', 'u16', 'u32'}
PARTS = {'BIT', 'Bit', 'bit', 'B', 'b', 'bits', 'Bits', 'BITS', 'MB', 'MBits'}
TYPE_START = r'(?:static|const|volatile|void|int|char|short|long|unsigned|signed|float|double|struct|union|enum|extern|inline|_Bool|bool|u?int\d+_t|[a-z]\w*_t|[uUsS](?:8|16|32)|BYTE|WORD|DWORD)\b'


def blank(text):
    return re.sub(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'', lambda m: ' ' * len(m.group()) if '\n' not in m.group()
                  else re.sub(r'[^\n]', ' ', m.group()), text, flags=re.S)


class Declarations:
    """What is known so far. `text` is the preprocessed file, so uses inside project macros are seen too."""

    def __init__(self, text, family='generic', cxx=False):
        self.text = blank(re.sub(r'^#[^\n]*$', '', text, flags=re.M))
        self.family, self.cxx = family, cxx
        self.own_bool = bool(re.search(r'\btypedef\b[^;]*\bbool\s*;', self.text))  # the project has its own bool
        self.width = REGISTER.get(family, 'uint32_t')
        self.macros, self.types, self.variables, self.functions = {}, {}, {}, {}
        self.groups = {}      # register groups: name -> {'members': tree, 'pointer': bool}
        self.records = {}     # structures behind type names: type -> {member: C type}
        self.numbers = {}     # constants with made-up values
        self.rejected = set()
        self.next_number = 2

    # -------------------------------------------------------- how a name is used

    def uses(self, name, limit=400):
        found = []
        for match in re.finditer(r'(?<![\w.])(?<!->)' + re.escape(name) + r'(?!\w)', self.text):
            found.append((self.text[max(0, match.start() - 60):match.start()], self.text[match.end():match.end() + 90]))
            if len(found) >= limit:
                break
        return found

    @staticmethod
    def _assigned(before, after):
        return bool(re.match(r'\s*(?:=(?!=)|[|&^+\-*/%]=|<<=|>>=|\+\+|--)', after) or re.search(r'(?:\+\+|--)\s*$', before))

    @staticmethod
    def _address(before):
        return bool(re.search(r'(?:[(,=?:]|return)\s*&\s*$', before))

    def _largest(self, name):
        """The largest number this name is set to or compared with, to choose its width."""
        largest = 0
        for before, after in self.uses(name):
            for pattern, where in ((r'\s*(?:=|==|!=|<=?|>=?|\|=|&=|\+=|-=)\s*(0[xX][0-9A-Fa-f]+|\d+)', after),):
                match = re.match(pattern, where)
                if match:
                    largest = max(largest, int(match.group(1), 0) if not re.fullmatch(r'0\d+', match.group(1)) else int(match.group(1), 8))
        return largest

    def register_type(self, name):
        largest = self._largest(name)
        order = ['uint8_t', 'uint16_t', 'uint32_t']
        need = 0 if largest <= 0xFF else 1 if largest <= 0xFFFF else 2
        return order[max(order.index(self.width), need)]

    # -------------------------------------------------------- groups of registers

    def _tree(self, name, arrow):
        """Members used after `name`, nested as written: PORT0.PODR.BIT.B3 -> {PODR: {BIT: {B3: {}}}}."""
        root = {}
        step = r'\s*(?:\.|->)\s*([A-Za-z_]\w*)(\s*\[[^\]]*\])?'
        for match in re.finditer(r'(?<![\w.])(?<!->)' + re.escape(name) + r'(?!\w)(?:\s*\[[^\]]*\])?((?:\s*(?:\.|->)\s*[A-Za-z_]\w*(?:\s*\[[^\]]*\])?)+)(\s*(?:=(?!=)|[|&^+\-]=|==|!=|<=?|>=?)\s*(0[xX][0-9A-Fa-f]+|\d+)?)?', self.text):
            node = root
            for member, index in re.findall(step, match.group(1)):
                node = node.setdefault(member, {'': {'array': False, 'largest': 0}})
                node['']['array'] = node['']['array'] or bool(index)
            if match.group(3):
                literal = match.group(3)
                node['']['largest'] = max(node['']['largest'], int(literal, 0) if not re.fullmatch(r'0\d+', literal) else int(literal, 8))
        return root

    def _fields(self, members, bitwise, indent='    '):
        """C fields for the members of a group. Names ending in a digit sit at that bit when the parent is a bit view."""
        lines = []
        names = [m for m in members if m]
        if bitwise:
            numbered, others = {}, []
            for member in names:
                info = members[member]['']
                match = re.search(r'(?<!\d)([0-7])$', member)
                position = INTCON.get(member) if self.family == 'pic' and self._is_intcon(names) else int(match.group(1)) if match else None
                nested = [m for m in members[member] if m]
                if position is not None and info['largest'] <= 1 and not nested and position not in numbered:
                    numbered[position] = member
                else:
                    others.append(member)
            if numbered:
                filled = ', '.join(f'{numbered.get(i, f"tf_bit{i}")}:1' for i in range(8))
                lines.append(f'{indent}volatile uint8_t {filled};')
            for member in others:
                info = members[member]['']
                nested = [m for m in members[member] if m]
                if nested:
                    lines += self._member(member, members[member], indent)
                elif info['largest'] <= 1 and not info['array']:
                    lines.append(f'{indent}volatile uint8_t {member}:1;')
                else:
                    lines.append(f'{indent}volatile {"uint8_t" if info["largest"] <= 0xFF else "uint16_t"} {member}{"[32]" if info["array"] else ""};')
            return lines
        for member in names:
            lines += self._member(member, members[member], indent)
        return lines

    @staticmethod
    def _is_intcon(names):
        return any(n in ('GIE', 'PEIE', 'GIEH', 'GIEL', 'T0IE', 'TMR0IE', 'T0IF', 'TMR0IF') for n in names)

    def _member(self, name, node, indent):
        info = node['']
        children = {k: v for k, v in node.items() if k}
        suffix = '[32]' if info['array'] else ''
        if not children:
            width = self.width if info['largest'] <= 0xFF or self.width != 'uint8_t' else 'uint16_t'
            if info['largest'] > 0xFFFF:
                width = 'uint32_t'
            return [f'{indent}volatile {width} {name}{suffix};']
        whole = [c for c in children if c in WHOLE]
        parts = [c for c in children if c in PARTS and any(m for m in children[c] if m)]
        lines = []
        if whole and parts:
            # The same register seen whole and bit by bit: numbered bits share its memory.
            lines.append(f'{indent}union {{')
            for child in whole:
                lines += self._member(child, children[child], indent + '    ')
            for child in parts:
                lines.append(f'{indent}    struct {{')
                lines += self._fields(children[child], True, indent + '        ')
                lines.append(f'{indent}    }} {child};')
            for child in children:
                if child not in whole and child not in parts:
                    lines += self._member(child, children[child], indent + '    ')
            lines.append(f'{indent}}} {name}{suffix};')
        else:
            lines.append(f'{indent}struct {{')
            for child in children:
                if child in parts:
                    lines.append(f'{indent}    struct {{')
                    lines += self._fields(children[child], True, indent + '        ')
                    lines.append(f'{indent}    }} {child};')
                else:
                    lines += self._member(child, children[child], indent + '    ')
            lines.append(f'{indent}}} {name}{suffix};')
        return lines

    # -------------------------------------------------------- deciding what an unknown name is

    def name(self, name):
        """Declare one unknown name from how it is used. True when something new was added."""
        if name in self.known() or name in KEYWORDS or name in self.rejected:
            return False
        if name in TYPES and re.search(r'(?<!\w)' + re.escape(name) + r'(?:\s+\*?\s*\w|\s*\*|\s*\))', self.text):
            self.types[name] = f'typedef {TYPES[name]} {name};'
            return True
        if name in VALUES:
            self.macros[name] = str(VALUES[name])
            return True
        if self._chip_name(name):
            return True
        uses = self.uses(name)
        dotted = [after for _, after in uses if re.match(r'\s*(?:\[[^\]]*\]\s*)?\.\s*[A-Za-z_]', after)]
        arrows = [after for _, after in uses if re.match(r'\s*->', after)]
        calls = [after for _, after in uses if re.match(r'\s*\(', after)]
        if dotted or arrows:
            self.groups[name] = {'members': self._tree(name, bool(arrows)), 'pointer': bool(arrows),
                                 'array': any(re.match(r'\s*\[', after) for _, after in uses)}
            return True
        if calls and not any(self._assigned(b, a) for b, a in uses):
            if self.cxx:
                return self.function(name, '?', [self._argument(a) for a in self._arguments(calls[0])])
            return False  # C declares it by itself; its types are read from the call
        alone = [1 for before, after in uses if re.match(r'\s*;', after) and re.search(r'[;{}]\s*$', before)]
        if uses and len(alone) == len(uses):
            self.macros[name] = f'tf_asm("{name}")'  # EALLOW;  EnableInterrupts;  a step without a value
            return True
        if any(self._assigned(b, a) or self._address(b) for b, a in uses):
            self.variables[name] = (f'volatile {self.register_type(name)}', '')
            return True
        if any(re.match(r'\s*\[', after) for _, after in uses):
            self.variables[name] = (f'volatile {self.register_type(name)}', '[256]')
            return True
        if self._constant(name, uses):
            self.number(name)
        else:
            self.variables[name] = (f'volatile {self.register_type(name)}', '')
        return True

    def _constant(self, name, uses):
        """A value that is only read: a constant, or a register the hardware fills in?"""
        for before, after in uses:
            if re.search(r'\bcase\s*$', before) or re.search(r'\w\s+\w+\s*\[\s*$', before) or re.search(r'(?:[{,]|\]\s*=)\s*$', before) and re.match(r'\s*[,}]', after):
                return True
        if self.family in REGISTER and '_' not in name.strip('_'):
            return False  # RCREG, ADRESH, SBUF: the short names of a small chip's registers
        inside_call = sum(1 for before, after in uses if re.search(r'[(,|]\s*$', before) and re.match(r'\s*[,)|]', after))
        return inside_call * 2 >= len(uses) or name.isupper() and '_' in name or self.family not in REGISTER

    def _chip_name(self, name):
        """Names whose place is fixed by the chip's core."""
        if self.family == 'mcs51':
            match = re.fullmatch(r'P([0-7])_?([0-7])', name)
            if match and f'P{match.group(1)}' in ('P0', 'P1', 'P2', 'P3'):
                self.macros[name] = f'TF_BIT(tf_sfr[0x{SFR_8051["P" + match.group(1)]:02X}], {match.group(2)})'
                return True
            if name in SFR_8051:
                self.macros[name] = f'(*(volatile uint8_t *)&tf_sfr[0x{SFR_8051[name]:02X}])'
                return True
            if name in BIT_OF_8051:
                register, index = BIT_OF_8051[name]
                self.macros[name] = f'TF_BIT(tf_sfr[0x{SFR_8051[register]:02X}], {index})'
                return True
            if name in ('XBYTE', 'PBYTE', 'CBYTE', 'DBYTE'):
                self.macros[name] = '((volatile uint8_t *)tf_low_memory)'
                return True
            if name in ('XWORD', 'CWORD', 'PWORD', 'DWORD_'):
                self.macros[name] = '((volatile uint16_t *)tf_low_memory)'
                return True
        if self.family == 'stm8':
            match = re.fullmatch(r'P([A-I])_(ODR|IDR|DDR|CR1|CR2)(_bit)?', name)
            if match:
                address = 0x5000 + 5 * (ord(match.group(1)) - 65) + ('ODR', 'IDR', 'DDR', 'CR1', 'CR2').index(match.group(2))
                if match.group(3):
                    # PB_ODR_bit.ODR5 (IAR): bit 5 of the same register
                    self.types.setdefault('tf_port_bits', 'typedef struct { unsigned char ' + ', '.join(f'tf_{i}:1' for i in range(8)) + '; } tf_port_bits;')
                    prefix = match.group(2) if match.group(2) in ('ODR', 'IDR', 'DDR') else {'CR1': 'C1', 'CR2': 'C2'}[match.group(2)]
                    kind = f'tf_{match.group(2)}_bits'
                    self.types[kind] = 'typedef struct { unsigned char ' + ', '.join(f'{prefix}{i}:1' for i in range(8)) + f'; }} {kind};'
                    self.macros[name] = f'(*(volatile {kind} *)&tf_low_memory[0x{address:04X}])'
                else:
                    self.macros[name] = f'(*(volatile uint8_t *)&tf_low_memory[0x{address:04X}])'
                return True
        if self.family == 'pic':
            match = re.fullmatch(r'(R|RP|LAT|TRIS)([A-L])([0-7])', name)
            if match and match.group(1) != 'RP':
                register = {'R': 'PORT'}.get(match.group(1), match.group(1)) + match.group(2)
                self._pic_register(register)
                self.macros[name] = f'TF_BIT(chip_{register}.whole, {match.group(3)})'
                return True
            if name in INTCON:
                self._pic_register('INTCON')
                self.macros[name] = f'TF_BIT(chip_INTCON.whole, {INTCON[name]})'
                return True
            base = name[:-4] if name.endswith('bits') else name
            if name.endswith('bits') or f'{name}bits' in self.text:
                self._pic_register(base)
                return True
        return False

    def _pic_register(self, register):
        """PORTB and PORTBbits.RB3 are the same register, seen whole and bit by bit."""
        if register in self.groups:
            return
        self.groups[register] = {'members': self._tree(register + 'bits', False), 'pointer': False, 'pic': True, 'array': False}

    def number(self, name):
        match = re.search(r'(?:PIN|BIT|Pin|Bit|CH|CHANNEL)_?(\d{1,2})$', name)
        if match and int(match.group(1)) < 32 and re.search(r'PIN|BIT|Pin|Bit', name):
            self.numbers[name] = 1 << int(match.group(1))
        else:
            self.numbers[name] = self.next_number
            self.next_number += 1

    # -------------------------------------------------------- functions

    @staticmethod
    def _arguments(after):
        level, current, out = 0, '', []
        for ch in after.lstrip()[0:]:
            if ch in '([':
                level += 1
                if level == 1:
                    continue
            elif ch in ')]':
                level -= 1
                if level == 0:
                    break
            if ch == ',' and level == 1:
                out.append(current)
                current = ''
            else:
                current += ch
        return [a.strip() for a in out + [current] if a.strip()]

    @staticmethod
    def _argument(written):
        return 'const char *' if written.startswith('"') or not written else 'long'

    def function(self, name, result, parameters):
        """A function seen only in calls: name, result type ('?' when unused) and the types of the arguments passed."""
        if name in self.rejected or name in KEYWORDS or not re.fullmatch(r'[A-Za-z_]\w*', name):
            return False
        fixed = []
        for parameter in parameters:
            constant = parameter.endswith(' =constant')
            parameter = parameter.removesuffix(' =constant').strip()
            if parameter in ('float',):
                parameter = 'double'
            if parameter == 'char *' and constant:
                parameter = 'const char *'
            fixed.append((parameter or 'int', constant))
        known = self.functions.get(name)
        if known is None:
            self.functions[name] = [result, [p for p, _ in fixed], [c for _, c in fixed]]
            return True
        changed = False
        if known[0] in ('?', 'void') and result not in ('?', 'void'):
            known[0], changed = result, True
        for index, (parameter, constant) in enumerate(fixed):
            if index >= len(known[1]):
                known[1].append(parameter)
                known[2].append(constant)
                changed = True
            elif known[2][index] and not constant and known[1][index] != parameter:
                known[1][index], known[2][index], changed = parameter, False, True  # a variable says more than a plain number
        return changed

    def calls(self, text):
        """Lines written by the compiler plugin: name|result|argument|argument..."""
        changed = False
        for line in text.splitlines():
            parts = line.split('|')
            if len(parts) >= 2 and parts[0] not in self.functions or len(parts) >= 2 and parts[0] in self.functions:
                changed = self.function(parts[0], parts[1], parts[2:]) or changed
        return changed

    # -------------------------------------------------------- unknown types

    def type(self, name):
        if name in self.known() or name in KEYWORDS or name in self.rejected:
            return False
        if name in TYPES:
            self.types[name] = f'typedef {TYPES[name]} {name};'
            return True
        if re.search(r'(?<!\w)' + re.escape(name) + r'\s+' + TYPE_START, self.text):
            self.macros[name] = ''  # INLINE void f(void), ICACHE_RAM_ATTR void isr(void): an attribute, not a type
            return True
        if re.search(r'^(?:e|E)\w*|(?:Type|_e|_enum|State|Status|Mode|Level|Cmd|[a-z_](?:status|state|err|error|result|mode))(?:_t|Def|TypeDef)?$', name) and not self._holds_members(name):
            self.types[name] = f'typedef int {name};'
            return True
        self.records[name] = {}
        return True

    def _holds_members(self, name):
        for match in re.finditer(r'(?<!\w)' + re.escape(name) + r'\s*(?:const\s*)?\**\s*(?:const\s*)?([A-Za-z_]\w*)', self.text):
            if re.search(r'(?<![\w.])' + re.escape(match.group(1)) + r'\s*(?:\.|->)\s*[A-Za-z_]', self.text):
                return True
        return False

    def member(self, owner, name):
        """`owner` has no member `name`: add it when the structure is one of ours."""
        for record, members in self.records.items():
            if re.search(r'(?<!\w)' + re.escape(record) + r'(?!\w)', owner) or f'tf_{record}' in owner:
                if name in members:
                    return False
                called = re.search(r'(?:\.|->)\s*' + re.escape(name) + r'\s*\(', self.text)
                indexed = re.search(r'(?:\.|->)\s*' + re.escape(name) + r'\s*\[', self.text)
                members[name] = f'int (*{name})()' if called else f'uint32_t {name}[64]' if indexed else f'uint32_t {name}'
                return True
        for group, info in self.groups.items():
            if f'tf_{group}' in owner:
                fresh = self._tree(group, info['pointer'])
                if fresh != info['members']:
                    info['members'] = fresh
                    return True
        return False

    # -------------------------------------------------------- reading the compiler's messages

    def absorb(self, log):
        """Learn from one compiler run. True when the declarations changed, so another run is worth it."""
        changed = False
        lines = log.splitlines()
        for index, line in enumerate(lines):
            if 'error:' not in line and 'warning:' not in line:
                continue
            for pattern, action in (
                (QUOTE + r' undeclared', self.name), (QUOTE + r' was not declared in this scope', self.name), (QUOTE + r' has not been declared', self.type),
                (r'unknown type name ' + QUOTE, self.type), (QUOTE + r' does not name a type', self.type),
                (r'storage size of ' + QUOTE + r' isn\S+t known', lambda n: False),
            ):
                match = re.search(pattern, line)
                if match and re.fullmatch(r'[A-Za-z_]\w*', match.group(1)):
                    changed = action(match.group(1)) or changed
                    break
            else:
                match = re.search(QUOTE + r'(?: \{aka [^}]*\})? has no member named ' + QUOTE, line)
                if match:
                    changed = self.member(match.group(1), match.group(2)) or changed
                    continue
                match = re.search(r'conflicting (?:types for|declaration of C function|declaration) ' + QUOTE, line) or re.search(r'static declaration of ' + QUOTE + r' follows', line) \
                    or re.search(QUOTE + r' redeclared as different kind', line) or re.search(r'redefinition of ' + QUOTE, line) or re.search(r'ambiguating new declaration of ' + QUOTE, line)
                if match:
                    changed = self.drop(re.findall(r'[A-Za-z_]\w*(?=\s*\(|$)', match.group(1))[:1] or [match.group(1)]) or changed
                    continue
                match = re.search(r"expected .* before " + QUOTE, line)
                if match:
                    changed = self._attribute_before(lines, index, match.group(1)) or changed
                    continue
                if re.search(r'request for member .* in something not a structure|invalid type argument of .->.|subscripted value is neither', line):
                    changed = self._regroup(lines[index:index + 4]) or changed
        return changed

    def _attribute_before(self, lines, index, token):
        """void ICACHE_RAM_ATTR isr(void): the unknown word in front of the place the compiler stopped at is an attribute."""
        source = next((l.split('|', 1)[1] for l in lines[index + 1:index + 3] if re.match(r'\s*\d+\s*\|', l)), '')
        position = source.find(token)
        words = re.findall(r'[A-Za-z_]\w*', source[:position]) if position > 0 else []
        for word in reversed(words):
            if word in KEYWORDS or word in self.known() or re.fullmatch(r'u?int\d+_t|size_t', word):
                continue
            if word.isupper() or word.startswith('__') or word.endswith(('_ATTR', '_attr')):
                self.macros[word] = ''
                return True
            break
        return False

    def _regroup(self, lines):
        """A name first taken for a number turns out to be a group of registers."""
        source = next((l.split('|', 1)[1] for l in lines[1:] if re.match(r'\s*\d+\s*\|', l)), '')
        for name in re.findall(r'([A-Za-z_]\w*)\s*(?:\[[^\]]*\]\s*)?(?:\.|->)', source):
            if name in self.variables or name in self.numbers:
                self.variables.pop(name, None)
                self.numbers.pop(name, None)
                return self.name(name)
        return False

    def drop(self, names):
        """Our declaration disagrees with one the project makes later: the project's stands."""
        changed = False
        for name in names:
            for table in (self.macros, self.types, self.variables, self.functions, self.groups, self.records, self.numbers):
                if table.pop(name, None) is not None:
                    changed = True
            self.rejected.add(name)
        return changed

    def known(self):
        names = set(self.macros) | set(self.types) | set(self.variables) | set(self.functions) | set(self.groups) | set(self.records) | set(self.numbers)
        return names | {f'{g}bits' for g, info in self.groups.items() if info.get('pic')}

    def __bool__(self):
        return bool(self.known())

    # -------------------------------------------------------- the header

    def render(self):
        out = ['/* Names this file uses whose vendor header is not in the project, declared by Tracefold from how the code uses them.',
               '   Registers are plain memory a test can set and read. The values of the constants are made up. */',
               '#ifndef TF_SDK_NAMES_H', '#define TF_SDK_NAMES_H', '#include <stdint.h>', *([] if self.own_bool else ['#include <stdbool.h>']), '#include <stddef.h>', '#ifdef __cplusplus', 'extern "C" {', '#endif']
        out += list(self.types.values())
        for name in self.records:
            out.append(f'typedef struct tf_{name} {name};')
        for name, members in self.records.items():
            fields = ' '.join(f'{m};' for m in members.values()) or 'uint32_t tf_empty;'
            out.append(f'struct tf_{name} {{ {fields} }};')
        for name, value in self.macros.items():
            out.append(f'#ifndef {name}\n#define {name} {value}'.rstrip() + '\n#endif')
        for name, value in self.numbers.items():
            out.append(f'#ifndef {name}\n#define {name} {value if value < 1 << 16 else hex(value)}\n#endif')
        for name, info in self.groups.items():
            if info.get('pic'):
                fields = self._fields(info['members'], True, '        ') or ['        volatile uint8_t tf_bit0:1;']
                out += ['typedef union {', f'    volatile {self.register_type(name)} whole;', '    struct {', *fields, '    } bits;', f'}} tf_{name}_t;',
                        f'extern tf_{name}_t chip_{name};', f'#define {name} chip_{name}.whole', f'#define {name}bits chip_{name}.bits']
                continue
            bitwise = bool(re.search(r'(?:_bit|bits|Bits|_BIT)$', name))
            fields = self._fields(info['members'], bitwise) or ['    volatile uint32_t tf_empty;']
            out += ['typedef struct {', *fields, f'}} tf_{name}_t;']
            if info['pointer']:
                out += [f'extern tf_{name}_t chip_{name}[1];', f'#define {name} chip_{name}']
            else:
                out.append(f'extern tf_{name}_t {name}{"[16]" if info["array"] else ""};')
        for name, (ctype, suffix) in self.variables.items():
            out.append(f'extern {ctype} {name}{suffix};')
        generic = []
        for name, (result, parameters, _) in self.functions.items():
            result = 'int' if result == '?' else result
            if self.cxx:
                generic.append(f'template <class... T> inline int {name}(T...) {{ tf_asm("{name}()"); return 0; }}')
                continue
            result, parameters = self._visible(result), [self._visible(p) for p in parameters]
            passed = ['int' if re.fullmatch(r'(?:const |volatile )*(?:u?int(?:8|16)_t|(?:unsigned |signed )?(?:char|short(?: int)?)|_Bool|[uUsS](?:8|16)|BYTE|WORD|bool)', p) else p for p in parameters]
            out.append(f'{result} {name}({", ".join(passed) if passed else "void"});')
        out += ['#ifdef __cplusplus', '}', *generic, '#endif', '#endif', '']
        return '\n'.join(out)

    def _visible(self, ctype):
        """This header comes before the project's own, whose type names it cannot use: a pointer to one becomes void *."""
        base = re.sub(r'\b(?:const|volatile)\b|\*', ' ', ctype).split()
        plain = {'void', 'char', 'short', 'int', 'long', 'unsigned', 'signed', 'float', 'double', '_Bool', 'bool', 'size_t'}
        if all(w in plain or re.fullmatch(r'u?int\d+_t', w) or w in self.types or w in self.records for w in base):
            return ctype
        return ('const void *' if ctype.startswith('const') else 'void *') if '*' in ctype else 'int'

    def summary(self):
        return {'registers': sorted(set(self.variables) | set(self.groups)), 'constants': sorted(self.numbers), 'types': sorted(set(self.records) | {t for t in self.types if not t.startswith('tf_')}),
                'functions': sorted(self.functions)}
