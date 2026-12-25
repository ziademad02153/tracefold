"""C/C++ firmware provider: host builds of embedded modules in the tracefold-cpp container.

Each module is compiled on its own with the project's headers. Everything it calls outside itself
(HAL, drivers, other modules, RTOS, SDK) is replaced by automatic fakes, and peripheral registers are
backed by ordinary memory, so firmware logic runs and is checked without a board. Tests run with
memory and undefined-behaviour checking, one process per test.
"""
import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path, PurePosixPath
from time import monotonic, time
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from execution_core.contracts import ProviderError, identity, report
from . import cpp_chips, cpp_dialects
from .cpp_chips import FAMILIES
from .cpp_projects import read_projects, settings_for
from .docker_worker import command, remove, run_args

IMAGE = 'tracefold-cpp:3'
RUNNER_DIR = Path(__file__).resolve().parent.parent / 'runner' / 'cpp'
HARNESS = Path(__file__).with_name('cpp_harness.py')
# What runs inside the container: the harness and the standard-library modules it imports.
HARNESS_FILES = (HARNESS, Path(__file__).with_name('cpp_declarations.py'))
SOURCE_EXT = ('.c', '.cpp', '.cc', '.cxx', '.ino')
HEADER_EXT = ('.h', '.hpp', '.hh', '.hxx')
# Folders that hold third-party or generated code: their headers are used, their sources are not tested.
VENDOR = {'drivers', 'cmsis', 'third_party', 'thirdparty', 'third-party', 'external', 'externals', 'vendor', 'vendors', 'middlewares',
          'middleware', '.pio', 'managed_components', 'libraries', 'sdk', 'hal_driver', 'stm32cubemx', 'freertos', 'lwip', 'fatfs',
          'usb_device', 'usb_host', 'tinyusb', 'mbedtls', 'googletest', 'unity', 'cmock', 'fff'}
SKIP = {'.git', 'build', 'builds', 'out', 'bin', 'obj', 'debug', 'release', 'node_modules', 'docs', 'doc', '.vscode', '.idea',
        'test', 'tests', 'testing', 'unit_tests', 'unittests', 'examples', 'example', 'samples', 'tracefold_tests'}
NOT_TESTED = re.compile(r'^(system_\w+|syscalls|sysmem|startup_\w+|\w+_hal_msp|\w+_hal_timebase_tim|retarget\w*|newlib\w*)\.(c|cpp)$', re.I)
ARCHIVES = Path(tempfile.gettempdir()) / 'tracefold-cpp-sources'
ARCHIVE_LIMIT = 1_500_000_000


def source_archive(snapshot, config=None):
    """One tar of the project per content version, kept for the next runs (the newest few are kept). Version control
    folders and files over 20 MB are left out. None when the project is too large to unpack into memory.

    Files written for another compiler (`sbit LED = P1^3;`, `@far @interrupt`, `#include "..\\Inc\\Main.h"`) travel as plain C
    with the same line numbers; what was rewritten is described in source.json next to the tar."""
    component = (config or {}).get('component_root', '.')
    hint = (config or {}).get('dialect', '')
    key = hashlib.sha256(f'{snapshot.path.resolve()}|{snapshot.content_hash}|{component}|{hint}|{cpp_dialects.VERSION}'.encode()).hexdigest()[:24]
    target = ARCHIVES / key / 'source.tar'
    if target.exists() and target.with_suffix('.json').exists():
        os.utime(target.parent)  # in use
        return target if target.stat().st_size <= ARCHIVE_LIMIT else None
    import io
    import tarfile
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f'source-{uuid4().hex[:8]}.partial')
    root = snapshot.path.resolve()
    base = root / component

    def source_text(name):
        path = base / name
        return path.read_bytes().decode('latin-1') if path.stat().st_size <= 8_000_000 else None

    changed, placed, dialect, defines = cpp_dialects.convert(walk(base), source_text, hint, skip=is_vendor)
    prefix = '' if component == '.' else component.strip('/') + '/'
    changed = {prefix + name: text for name, text in changed.items()}

    def keep(info):
        name = info.name.rsplit('/', 1)[-1]
        if name in ('.git', '.hg', '.svn') or (info.isfile() and info.size > 20_000_000) or not (info.isfile() or info.isdir()):
            return None
        info.uid = info.gid = 0
        info.uname = info.gname = ''
        info.mode = 0o755 if info.isdir() else 0o644
        return None if info.isfile() and info.name in changed else info

    with tarfile.open(partial, 'w') as tar:
        for child in sorted(root.iterdir()):
            tar.add(child, arcname=child.name, filter=keep)
        for name, text in sorted(changed.items()):
            data = text.encode('latin-1', errors='replace')
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))
    target.with_suffix('.json').write_text(json.dumps({'dialect': dialect, 'placed': placed, 'defines': defines, 'rewritten': sorted(changed)}), encoding='utf-8')
    partial.replace(target)
    # Another project may be building from its copy right now: only copies unused for two hours are removed.
    unused = [d for d in ARCHIVES.iterdir() if time() - d.stat().st_mtime > 7200]
    for old in sorted(unused, key=lambda d: d.stat().st_mtime)[:-4]:
        shutil.rmtree(old, ignore_errors=True)
    return target if target.stat().st_size <= ARCHIVE_LIMIT else None


def source_notes(snapshot, config):
    """What the copy that is built differs in: the compiler the code was written for and the names with a fixed address."""
    archive = source_archive(snapshot, config)
    try:
        return json.loads(archive.with_suffix('.json').read_text(encoding='utf-8')) if archive else {}
    except (OSError, ValueError):
        return {}


# Files are built in parallel inside the container: half the computer's cores, between 2 and 6.
MISTAKES_PER_FILE = 200  # planted mistakes tried per firmware file in a Thorough check, spread over the whole file
WORKERS = max(2, min(6, (os.cpu_count() or 4) // 2))
DEFINE = re.compile(r'[A-Za-z_]\w*(=[^\s"\'`$;|&<>]{0,150})?')

class Config(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    component_root: str = '.'
    family: str = 'generic'
    c_std: str = 'gnu11'
    cxx_std: str = 'gnu++17'
    include_dirs: list[str] = Field(default_factory=list, max_length=300)
    vendor_include_dirs: list[str] = Field(default_factory=list, max_length=300)
    defines: list[str] = Field(default_factory=list, max_length=200)
    test_timeout: int = Field(default=10, ge=2, le=60)
    memory_check: bool = True
    word_size: int = 64  # 32: int, long and pointers have 4 bytes, as on 32-bit microcontrollers
    plain_char: str = 'signed'  # what `char` without signed/unsigned means to the chip's compiler
    short_enums: bool = False  # an enum takes one byte when its values fit
    int_bytes: int = 4  # 2: the chip calculates with 16-bit int; the tests are repeated that way
    dialect: str = Field(default='', max_length=40)  # the vendor compiler the code was written for


# Settings added later, with the value that means "as before": profiles saved without them stay valid.
LATER_SETTINGS = {'word_size': 64, 'plain_char': 'signed', 'short_enums': False, 'int_bytes': 4, 'dialect': ''}


def inputs_identity(config):
    """Identity of the settings an environment was prepared for."""
    return identity({k: v for k, v in config.items() if not (k in LATER_SETTINGS and v == LATER_SETTINGS[k])})


def compiler_errors(log, limit=6000):
    """The error lines of a compiler/linker log with their source excerpt, without notes about macro expansion."""
    lines = log.splitlines()
    picked = []
    for index, line in enumerate(lines):
        if re.search(r'\b(error|undefined reference|multiple definition)\b', line) and 'note:' not in line:
            picked.append(line.strip())
            for extra in lines[index + 1:index + 3]:
                if re.match(r'\s+\d*\s*\|', extra):
                    picked.append(extra.rstrip())
    text = '\n'.join(dict.fromkeys(picked)) or log[-limit:]
    return text[:limit]


def relative(value, allow_dot=True):
    if value == '.' and allow_dot:
        return value
    if not value or PurePosixPath(value).is_absolute() or any(p in ('', '.', '..') or '\\' in p or ':' in p for p in value.split('/')):
        raise ProviderError('Use a repository-relative path without parent traversal.')
    return value


def _parts(path):
    return {part.lower() for part in PurePosixPath(path).parts[:-1]}


def walk(root, limit=20000):
    """Files under root, skipping build output, tools and documentation folders."""
    found = []
    stack = [root]
    while stack and len(found) < limit:
        folder = stack.pop()
        try:
            entries = sorted(folder.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.is_dir():
                name = entry.name.lower()
                if name == '.pio' and (entry / 'libdeps').is_dir():
                    # PlatformIO keeps the project's libraries here after the first build on the developer's computer.
                    stack.append(entry / 'libdeps')
                    continue
                if name in SKIP - {'test', 'tests', 'testing', 'unit_tests', 'unittests'} or name.startswith(('cmake-build', '.')):
                    continue
                stack.append(entry)
            elif entry.is_file():
                found.append(entry.relative_to(root).as_posix())
    return found


def is_vendor(path):
    return bool(_parts(path) & VENDOR) or any(p.lower().startswith(('stm32', 'cmsis')) and 'driver' in path.lower() for p in PurePosixPath(path).parts)


def is_test_path(path):
    name = PurePosixPath(path).name.lower()
    return bool(_parts(path) & {'test', 'tests', 'testing', 'unit_tests', 'unittests'}) or name.startswith('test_') or re.search(r'_tests?\.(c|cc|cpp)$', name)


def read(path, limit=400000):
    try:
        if path.stat().st_size > limit:
            return ''
        return path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return ''


def module_symbols(source, cxx=False):
    """Functions a module defines for others (non-static), and for C++ the classes it implements."""
    text = re.sub(r'/\*.*?\*/|//[^\n]*', '', source, flags=re.S)
    names = []
    for match in re.finditer(r'^[ \t]*(?!static\b)(?:[A-Za-z_][\w\s\*&:<>,]*?[\s\*&])([A-Za-z_][\w:~]*)\s*\(([^;{}]*)\)\s*(?:const\s*)?(?:noexcept\s*)?\{', text, re.M):
        name = match.group(1)
        if name in ('if', 'while', 'for', 'switch', 'return', 'sizeof', 'main') or name.startswith('__'):
            continue
        names.append(name)
    return list(dict.fromkeys(names))


TARGETS = {'stm8': r'-mstm8', 'mcs51': r'-mmcs51', 'msp430': r'-mmcu=msp430|msp430-(?:elf-)?gcc', 'rl78': r'rl78-elf', 'rx': r'rx-elf', 'avr': r'-mmcu=at|avr-gcc', 'cortex-m': r'-mcpu=cortex-m',
           'riscv': r'riscv\w*-(?:unknown-)?elf', 'pic': r'\bxc8\b|-mpic1'}


def detect_family(texts, files, projects=(), dialect='', build=''):
    """The hardware family with the most evidence: the chip an IDE project names, the words of a vendor's compiler, then the
    vendor headers that are included."""
    joined = '\n'.join(texts)
    if any(f.endswith('.ino') for f in files) or re.search(r'#\s*include\s*[<"]Arduino\.h[>"]', joined):
        return 'arduino'
    scores = cpp_chips.header_votes(texts, files)
    if any(PurePosixPath(f).name in ('sdkconfig', 'sdkconfig.defaults') for f in files):
        scores['esp32'] = scores.get('esp32', 0) + 5
    for project in projects:
        family = cpp_chips.family_of_chip(project.chip) if project.chip else ''
        if family:
            scores[family] = scores.get(family, 0) + 50
    if dialect in cpp_dialects.FAMILY_OF:
        family = cpp_dialects.FAMILY_OF[dialect]
        scores[family] = scores.get(family, 0) + {'armcc': 2, 'cosmic': 5}.get(dialect, 30)
    for family, pattern in TARGETS.items():  # the compiler a Makefile calls
        if re.search(pattern, build):
            scores[family] = scores.get(family, 0) + 25
    best = max(scores, key=lambda k: scores[k], default='generic')
    return best if scores.get(best) else 'generic'


def ide_settings(projects):
    """Symbols and header folders of the IDE projects, in their own order (the order decides between headers of one name)."""
    defines, folders = [], []
    for project in projects[:1]:
        defines += project.defines
        folders += project.include_dirs
    chip = projects[0].chip if projects else ''
    if projects and re.match(r'PIC1', chip, re.I):
        defines.append('_' + re.sub(r'\W', '', chip)[3:].upper())
    if chip.upper().startswith('MSP430'):
        defines.append(f'__{chip.upper()}__')
    return [d for d in dict.fromkeys(defines) if DEFINE.fullmatch(d)], folders


def detect_defines(root, files, family):
    """Preprocessor symbols the project's own build passes to the compiler (Makefile, CMake, PlatformIO, STM32CubeMX)."""
    defines = []
    for name in files:
        lower = name.lower()
        if is_vendor(name):
            continue  # a library's own build settings are not the project's
        if PurePosixPath(lower).name == 'makefile' or lower.endswith('.mk'):
            text = read(root / name, 200000)
            # C_DEFS (STM32CubeMX), and any CFLAGS/CPPFLAGS/DEFINES assignment (hand-written Makefiles).
            for block in re.findall(r'^\s*(?:C_DEFS|\w*(?:CFLAGS|CPPFLAGS|DEFINES|DEFS))\s*[:+?]?=\s*((?:.*\\\n)*.*)$', text, re.M):
                defines += re.findall(r'(?<![\w-])-D\s*([A-Za-z_]\w*(?:=[^\s\\$()]+)?)', block)
        elif PurePosixPath(lower).name == 'cmakelists.txt':
            text = read(root / name, 200000)
            blocks = re.findall(r'(?:add_compile_definitions|add_definitions|target_compile_definitions)\s*\(([^)]*)\)', text, re.I)
            # Symbols collected in a variable first (STM32CubeMX's MX_Defines_Syms, symbols_SYMB ...), used by the calls above.
            blocks += re.findall(r'set\s*\(\s*\w*(?:SYMB|DEFINE|Define|_DEFS|_Defs)\w*\s+([^)]*)\)', text)
            for block in blocks:
                for token in block.split():
                    token = token.strip('"').removeprefix('-D')
                    # Upper-case symbols, or chip names such as STM32F103xB: target names and keywords in the same call
                    # are lower or mixed case without digits.
                    symbol = re.fullmatch(r'[A-Z_][A-Z0-9_]*(=[^\s$]+)?', token) or re.fullmatch(r'[A-Z][A-Z0-9]*\d[A-Za-z0-9_]*', token)
                    if symbol and token not in ('PRIVATE', 'PUBLIC', 'INTERFACE'):
                        defines.append(token)
        elif PurePosixPath(lower).name == 'platformio.ini':
            text = read(root / name, 100000)
            defines += re.findall(r'-D\s*([A-Za-z_]\w*(?:=[^\s]+)?)', text)
        elif lower.endswith('.ioc'):
            text = read(root / name, 400000)
            mcu = re.search(r'^Mcu\.(?:CPN|UserName|Name)=(STM32\w+)', text, re.M)
            if mcu:
                defines.append('USE_HAL_DRIVER')
                device = device_define(root, files, mcu.group(1))
                if device:
                    defines.append(device)
    if family == 'cortex-m' and not any(re.fullmatch(r'STM32\w+xx', d) for d in defines):
        device = device_define(root, files, None)
        if device:
            defines.append(device)
    if family == 'avr' and not any(d.startswith('__AVR_') for d in defines):
        defines.append('__AVR_ATmega328P__')
    if family in ('avr', 'arduino') and not any(d.startswith('F_CPU') for d in defines):
        defines.append('F_CPU=16000000UL')
    if family == 'arduino' and not any(d.startswith('__AVR_') for d in defines):
        chip = arduino_avr_chip(root, files)
        if chip:
            defines += [chip, 'ARDUINO_ARCH_AVR']
    if family == 'arduino' and not any(d.split('=')[0] == 'ARDUINO' for d in defines):
        # The Arduino IDE always passes its version; libraries choose Arduino.h over the pre-1.0 WProgram.h with it.
        defines.append('ARDUINO=10819')
    return list(dict.fromkeys(d for d in defines if DEFINE.fullmatch(d)))[:150]


AVR_BOARDS = {'uno': '328P', 'nano': '328P', 'pro': '328P', 'mini': '328P', 'atmega328': '328P', 'leonardo': '32U4', 'micro': '32U4',
              '32u4': '32U4', 'promicro': '32U4', 'esplora': '32U4', 'yun': '32U4', 'mega': '2560', '2560': '2560', '1280': '1280',
              '1284': '1284P', '644': '644P', 'attiny85': 'tiny85'}


def arduino_avr_chip(root, files):
    """The AVR chip define (for example __AVR_ATmega328P__) when an Arduino project is built for an AVR board, from
    platformio.ini, library.properties or the chip names its code checks for. None for other boards (ESP32, ARM...)."""
    own = [f for f in files if not is_vendor(f) or '.pio/libdeps' in f]
    for name in own:
        if PurePosixPath(name).name == 'platformio.ini':
            text = read(root / name, 100000).lower()
            if 'atmelavr' in text:
                board = re.search(r'^\s*board\s*=\s*(\S+)', text, re.M)
                key = next((k for k in AVR_BOARDS if board and k in board.group(1)), 'uno')
                return f'__AVR_ATmega{AVR_BOARDS[key]}__' if not AVR_BOARDS[key].startswith('tiny') else '__AVR_ATtiny85__'
            if re.search(r'platform\s*=\s*(espressif|ststm|nordic|atmelsam|teensy|raspberrypi)', text):
                return None
    texts = ' '.join(read(root / f, 200000) for f in [f for f in own if f.lower().endswith(SOURCE_EXT + HEADER_EXT)][:400])
    named = re.findall(r'__AVR_(ATmega\w+?|ATtiny\w+?)__', texts)
    architectures = ' '.join(read(root / f, 5000) for f in own if PurePosixPath(f).name == 'library.properties')
    avr_only = re.search(r'^architectures\s*=\s*avr\s*$', architectures, re.M | re.I)
    if architectures.strip() and not avr_only:
        return None  # a library for several kinds of boards: its portable code is the part to test
    if named or avr_only or re.search(r'#\s*include\s*<avr/io\.h>', texts):
        from collections import Counter
        common = [n for n in named if n in ('ATmega328P', 'ATmega32U4', 'ATmega2560', 'ATmega1280', 'ATmega644P', 'ATmega1284P', 'ATtiny85')]
        chip = Counter(common).most_common(1)[0][0] if common else 'ATmega328P'
        return f'__AVR_{chip}__'
    return None


def kconfig_header(root, files):
    """CONFIG_ settings of a Zephyr or ESP-IDF project as a header: the defaults declared in the project's Kconfig files,
    then the values chosen in prj.conf, sdkconfig or sdkconfig.defaults. None when the project has no Kconfig files."""
    own = [f for f in files if not is_vendor(f) and not is_test_path(f)]
    kconfig = [f for f in own if PurePosixPath(f).name.startswith('Kconfig')]
    chosen_files = [f for f in own if PurePosixPath(f).name in ('prj.conf', 'sdkconfig', 'sdkconfig.defaults')]
    if not kconfig and not chosen_files:
        return None
    values, kinds = {}, {}
    for name in kconfig[:200]:
        current, choice_default, kind = None, None, None
        for line in read(root / name, 400000).splitlines():
            text = line.split('#', 1)[0].strip()
            words = text.split()
            if not words:
                continue
            if words[0] in ('config', 'menuconfig') and len(words) > 1:
                current, kind = words[1], None
            elif words[0] == 'choice':
                current, choice_default = None, None
            elif words[0] == 'endchoice':
                if choice_default:
                    values.setdefault(choice_default, 'y')
                    kinds.setdefault(choice_default, 'bool')
                current = None
            elif words[0] in ('bool', 'tristate', 'int', 'hex', 'string') and current:
                kind = kinds[current] = 'bool' if words[0] == 'tristate' else words[0]
            elif words[0] in ('def_bool', 'def_int', 'def_hex', 'def_string') and current and len(words) > 1:
                kinds[current] = words[0][4:]
                if current not in values and ' if ' not in text:
                    values[current] = text.split(None, 1)[1].strip()
            elif words[0] == 'default' and len(words) > 1:
                value = text.split(None, 1)[1].split(' if ')[0].strip()
                if current is None:
                    choice_default = value
                elif current not in values:
                    values[current] = value
            elif words[0] in ('endmenu', 'menu', 'if', 'endif', 'source', 'rsource', 'osource', 'orsource', 'comment', 'mainmenu'):
                current = None
    for name in chosen_files:
        for line in read(root / name, 200000).splitlines():
            match = re.match(r'^\s*CONFIG_([A-Za-z0-9_]+)=(.*)$', line)
            unset = re.match(r'^\s*#\s*CONFIG_([A-Za-z0-9_]+) is not set', line)
            if match:
                values[match.group(1)] = match.group(2).strip()
            elif unset:
                values[unset.group(1)] = 'n'
    lines = ['/* Tracefold: CONFIG_ settings from the project\'s Kconfig defaults and configuration files. */', '#pragma once']
    for key in sorted(values):
        value, kind = values[key], kinds.get(key)
        if not re.fullmatch(r'[A-Za-z0-9_]+', key):
            continue
        if value in ('y', 'm'):
            lines.append(f'#define CONFIG_{key} 1')
        elif value == 'n':
            continue
        elif kind == 'string' or value.startswith('"'):
            text = value if value.startswith('"') and value.endswith('"') else '"' + value.replace('"', '') + '"'
            lines.append(f'#define CONFIG_{key} {text}')
        elif re.fullmatch(r'-?(0x[0-9A-Fa-f]+|\d+)', value):
            lines.append(f'#define CONFIG_{key} {value}')
        elif re.fullmatch(r'[A-Za-z_]\w*', value) and value in values and values[value] not in ('y', 'n', 'm'):
            continue  # a default that refers to another symbol's value; left out rather than guessed
    return '\n'.join(lines) + '\n' if len(lines) > 2 else None


def device_define(root, files, mcu):
    """STM32 device header symbol (for example STM32F407xx) from the device headers in the project."""
    headers = sorted({PurePosixPath(f).name[:-2] for f in files if re.fullmatch(r'stm32[a-z]\d\w+xx\.h', PurePosixPath(f).name.lower())
                      and not re.fullmatch(r'stm32[a-z]\dxx\.h', PurePosixPath(f).name.lower())})
    if mcu:
        best = [h for h in headers if mcu.lower().startswith(h.lower().removesuffix('xx'))]
        if best:
            return best[0].upper().removesuffix('XX') + 'xx'
    if len(headers) == 1:
        return headers[0].upper().removesuffix('XX') + 'xx'
    # The startup file is chosen per chip: startup_stm32f103xb.s means STM32F103xB.
    startups = {PurePosixPath(f).name.lower() for f in files if re.fullmatch(r'startup_stm32[a-z]\d\w*x\w\.(s|S)', PurePosixPath(f).name, re.I)}
    if len(startups) == 1:
        match = re.fullmatch(r'startup_stm32([a-z]\d\w*?)x(\w)\.s', startups.pop())
        if match:
            return 'STM32' + match.group(1).upper() + ('xx' if match.group(2) == 'x' else 'x' + match.group(2).upper())
    return None


def include_dirs(files, texts=()):
    dirs = {str(PurePosixPath(f).parent) for f in files if f.lower().endswith(HEADER_EXT)}
    headers = [f for f in files if f.lower().endswith(HEADER_EXT)]
    for written in sorted({w for t in texts for w in re.findall(r'#\s*include\s*"([^"]+/[^"]+)"', t)})[:400]:
        written = written.lstrip('./')
        for f in headers:
            if f == written or f.endswith('/' + written):
                dirs.add(f[:len(f) - len(written)].rstrip('/') or '.')
    dirs = sorted(dirs)
    project = [d for d in dirs if not is_vendor(d + '/x') and not is_test_path(d + '/x.h')]
    vendor = [d for d in dirs if is_vendor(d + '/x') and not is_test_path(d + '/x.h')]
    return project[:300], vendor[:300]


def firmware_roots(root, files):
    """Folders that each hold a separate firmware project (their own chip and build settings) when one folder contains
    several: a CubeMX .ioc, a PlatformIO, Keil or IAR project, a CubeIDE project, or a Makefile/CMake file that names a chip
    or a project. Empty when the folder is one project."""
    found = set()
    for name in files:
        if is_vendor(name) or is_test_path(name):
            continue
        path = PurePosixPath(name)
        folder = str(path.parent)
        marker = path.name.lower()
        if re.fullmatch(r'(?i)mdk.*|.*keil.*|ewarm.*|.*iar|stm32cubeide|sw4stm32|truestudio|e2studio|nbproject|project|projects?_?files?', path.parent.name) and marker.endswith(('.uvprojx', '.uvproj', '.ewp', '.cproject', '.xml')):
            folder = str(path.parent.parent)  # MDK-ARM/x.uvprojx describes the folder that holds Src and Inc
        if marker.endswith(('.ioc', '.uvprojx', '.uvproj', '.ewp')) or marker in ('platformio.ini', '.cproject') or marker == 'configurations.xml' and path.parent.name == 'nbproject':
            found.add(folder)
        elif marker == 'makefile' and re.search(r'C_DEFS|-mcpu=|^\s*MCU\s*[:?]?=|-D\s*STM32|-mmcu=', read(root / name, 200000), re.M):
            found.add(folder)
        elif marker == 'cmakelists.txt' and re.search(r'^\s*project\s*\(', read(root / name, 200000), re.M | re.I):
            found.add(folder)
    roots = sorted(f for f in found if f != '.')
    # A project folder inside another project folder (for example a CMake subproject) belongs to the outer one.
    roots = [r for r in roots if not any(r != o and r.startswith(o + '/') for o in roots)]
    return roots if len(roots) >= 2 else []


def owning_root(module, roots):
    return max((r for r in roots if module.startswith(r + '/')), key=len, default=None)


class CHostProvider:
    id = 'c-host'
    version = '1'
    capabilities = ('repository-snapshot', 'prepare-environment', 'collect-existing', 'run-existing', 'native-evidence', 'generate-suites',
                    'run-approved-suites', 'review-suites', 'triage-failures', 'measure-strength', 'strengthen-suites')

    # ------------------------------------------------------------ discovery

    def discover(self, snapshot, component):
        root = snapshot.path / relative(component)
        if not root.is_dir():
            raise ProviderError('Component root was not found in this snapshot.')
        files = walk(root)
        sources = [f for f in files if f.lower().endswith(SOURCE_EXT)]
        texts = [read(root / f, 200000)[:20000] for f in (sources + [f for f in files if f.lower().endswith(HEADER_EXT)])[:600]]
        projects_found = [p for p in read_projects(root, files) if not is_vendor(p.file)]
        compiler = next((p.compiler for p in projects_found if p.compiler), '')
        dialect = cpp_dialects.detect(texts, compiler)
        family = detect_family(texts, files, projects_found, dialect, '\n'.join(
            read(root / f, 200000) for f in files if not is_vendor(f) and (PurePosixPath(f).name.lower() in ('makefile', 'cmakelists.txt', 'platformio.ini') or f.endswith(('.mk', '.cmake')))))
        if dialect == 'armcc' and family != 'cortex-m':
            dialect = ''
        ide_defines, ide_folders = ide_settings(projects_found)
        project_dirs, vendor_dirs = include_dirs(files, texts)
        project_dirs, vendor_dirs = ([d for d in ide_folders if d in dirs] + [d for d in dirs if d not in ide_folders] for dirs in (project_dirs, vendor_dirs))
        ide = projects_found[0] if projects_found else None
        testable = [f for f in sources if not is_vendor(f) and not is_test_path(f) and not NOT_TESTED.match(PurePosixPath(f).name)
                    and (module_symbols(read(root / f, 300000)) or re.search(r'\bISR\s*\(|_IRQHandler\s*\(', read(root / f, 300000)))]
        build = [kind for kind, test in (('CMake', lambda f: PurePosixPath(f).name == 'CMakeLists.txt'), ('Make', lambda f: PurePosixPath(f).name.lower() == 'makefile'),
                                          ('PlatformIO', lambda f: f.endswith('platformio.ini')), ('ESP-IDF', lambda f: f.endswith('sdkconfig') or f.endswith('idf_component.yml')),
                                          ('STM32CubeMX', lambda f: f.endswith('.ioc')), ('Arduino', lambda f: f.endswith('.ino')),
                                          ('Keil', lambda f: f.endswith(('.uvprojx', '.uvproj'))), ('IAR', lambda f: f.endswith('.ewp')))
                 if any(test(f) for f in files if not is_vendor(f))]
        build += [t for t in dict.fromkeys(p.tool for p in projects_found) if t not in build and t not in ('VS Code', 'compile_commands.json')]
        config = {'component_root': component, 'family': family, 'c_std': 'gnu11', 'cxx_std': 'gnu++17',
                  'include_dirs': project_dirs, 'vendor_include_dirs': vendor_dirs, 'defines': list(dict.fromkeys(ide_defines + detect_defines(root, files, family)))[:200],
                  'test_timeout': 10, 'memory_check': True,
                  'word_size': cpp_chips.CHIPS[family].word_size, 'dialect': dialect,
                  **cpp_chips.build_settings(family, 32, ide.char if ide else '', ide.enums if ide else '')}
        if family == 'arduino':
            # Uno, Mega and other AVR boards: int has 2 bytes. ESP32 and ARM boards: 4.
            config['int_bytes'] = 2 if any(d.startswith('__AVR_') for d in config['defines']) else 4
        existing = [f for f in files if is_test_path(f) and f.lower().endswith(SOURCE_EXT)]
        projects = firmware_roots(root, files)
        return {'component_root': component, 'language': 'c' if not any(f.lower().endswith(('.cpp', '.cc', '.cxx')) for f in testable) else 'c/c++',
                'family': family, 'build_systems': build, 'recommended_config': config, 'execution_mode': 'docker',
                'source_files': len(sources), 'testable_modules': len(testable), 'vendor_files': sum(is_vendor(f) for f in sources),
                'test_files': len(existing), 'project_name': root.resolve().name, 'firmware_projects': projects[:100],
                'chip': ide.chip if ide else '', 'chip_family': cpp_chips.CHIPS[family].label, 'compiler_dialect': dialect,
                'limits': ['Firmware logic is built and run on this computer (x86) in a sandbox, not on the microcontroller',
                           'Hardware calls are replaced by automatic fakes and registers by ordinary memory; timing, interrupts '
                           'firing on their own and real peripheral behaviour are not simulated',
                           'Microcontroller code is built with 4-byte long and pointers and the chip compiler\'s own rule for plain char']
                + cpp_chips.limits(family, config['int_bytes'])
                + ([f'This folder holds {len(projects)} separate firmware projects; each file is built with the chip settings and '
                    'headers of its own project'] if projects else [])}

    @staticmethod
    def looks_like(snapshot, component='.'):
        """True when a project is C/C++ firmware rather than Python (used to choose a provider automatically)."""
        root = snapshot.path / component
        files = walk(root, 6000)
        c_files = sum(f.lower().endswith(SOURCE_EXT + HEADER_EXT) and not is_vendor(f) for f in files)
        py_files = sum(f.endswith('.py') for f in files)
        return c_files > 0 and c_files >= py_files

    def validate(self, snapshot, config):
        config = {key: value for key, value in config.items() if key not in ('resolved_inputs',)}
        try:
            parsed = Config.model_validate(config)
        except ValueError as failure:
            raise ProviderError('Invalid C/C++ configuration: ' + str(failure)) from failure
        config = parsed.model_dump()
        if config['word_size'] not in (32, 64):
            raise ProviderError('Word size must be 32 (like a 32-bit microcontroller) or 64.')
        if config['plain_char'] not in ('signed', 'unsigned') or config['int_bytes'] not in (2, 4) or not re.fullmatch(r'[a-z0-9-]*', config['dialect']):
            raise ProviderError('Plain char must be signed or unsigned, and int 2 or 4 bytes.')
        if config['family'] not in FAMILIES:
            raise ProviderError('Unknown hardware family. Use one of: ' + ', '.join(FAMILIES))
        if not re.fullmatch(r'(gnu|c)(89|90|99|11|17|18|2x|23)', config['c_std']) or not re.fullmatch(r'(gnu|c)\+\+(98|03|11|14|17|20|2a|23)', config['cxx_std']):
            raise ProviderError('Unsupported C or C++ language standard.')
        root = snapshot.path / relative(config['component_root'])
        if not root.is_dir():
            raise ProviderError('Component root does not exist.')
        for name in config['include_dirs'] + config['vendor_include_dirs']:
            relative(name)
        if any(not DEFINE.fullmatch(d) for d in config['defines']):
            raise ProviderError('Each define must look like NAME or NAME=value without spaces or shell characters.')
        return config

    # ------------------------------------------------------------ container

    def _image(self):
        try:
            code, output = command(['docker', 'info', '--format', '{{.ServerVersion}}'], seconds=25)
        except ProviderError as failure:
            raise ProviderError('Docker Desktop is not answering (it may still be starting). Wait until it shows "Engine running", then retry.') from failure
        if code != 0:
            raise ProviderError('Docker Desktop is not running on your machine. Please open Docker Desktop from the Windows Start menu to enable firmware testing.')
        code, output = command(['docker', 'image', 'inspect', '--format', '{{.Id}}', IMAGE], seconds=12)
        if code != 0:
            report('prepare', 'Building the C/C++ test toolchain (first time only, about 2 minutes)…')
            code, out = command(['docker', 'build', '-t', IMAGE, str(RUNNER_DIR)], seconds=900, limit=4_000_000)
            if code != 0:
                raise ProviderError('Could not build the C/C++ toolchain image: ' + out[-1500:])
            code, output = command(['docker', 'image', 'inspect', '--format', '{{.Id}}', IMAGE], seconds=12)
        return output.strip()

    def environment_usable(self, snapshot, config, environment):
        code, output = command(['docker', 'image', 'inspect', '--format', '{{.Id}}', IMAGE], seconds=12)
        return code == 0 and output.strip() == environment.get('id')

    def _job(self, config, environment, action, **extra):
        manifest = (environment or {}).get('manifest', {})
        root = '/source' + ('' if config['component_root'] == '.' else '/' + config['component_root'])
        roots = manifest.get('firmware_roots') or {}
        if roots and extra.get('units'):
            # Several firmware projects in one folder: each file builds with its own project's chip settings and headers.
            units = []
            for unit in extra['units']:
                owner = owning_root(unit['module'], list(roots))
                if owner:
                    settings = roots[owner]
                    unit = {**unit, 'defines': settings['defines'] + manifest.get('extra_defines', []),
                            'include_dirs': settings['include_dirs'], 'vendor_include_dirs': settings['vendor_include_dirs']}
                units.append(unit)
            extra = {**extra, 'units': units}
        states = manifest.get('modules') or {}
        if extra.get('units'):
            # Chip names whose vendor header is missing, as worked out for each file during preparation.
            extra = {**extra, 'units': [{**u, 'declarations': states[u['module']]['declarations']} if states.get(u['module'], {}).get('declarations') else u for u in extra['units']]}
        chip = cpp_chips.CHIPS[config['family']]
        return {'action': action, 'root': root, 'family': config['family'], 'c_std': config['c_std'], 'cxx_std': config['cxx_std'],
                'include_dirs': config['include_dirs'], 'vendor_include_dirs': config['vendor_include_dirs'], 'defines': config['defines'] + manifest.get('extra_defines', []),
                'shim_files': manifest.get('shim_files', {}), 'test_timeout': config['test_timeout'],
                'memory_check': config['memory_check'], 'word_size': config.get('word_size', 64), 'workers': WORKERS,
                'plain_char': config.get('plain_char', 'signed'), 'short_enums': config.get('short_enums', False), 'align8': chip.align8,
                'low_registers': chip.low_registers or bool(config.get('dialect')) and config['family'] == 'generic', 'dialect': config.get('dialect', ''),
                'int_bytes': config.get('int_bytes', 4), **extra}

    def _run(self, snapshot, job, seconds, limit=8_000_000):
        """Run the harness once in a fresh, network-less container; returns its JSON result."""
        name = 'tracefold-cpp-' + uuid4().hex
        marker = 'TRACEFOLD-CPP-' + uuid4().hex + ':'
        with tempfile.TemporaryDirectory(prefix='tracefold-cpp-') as temporary:
            control = Path(temporary)
            component = job.get('root', '/source').removeprefix('/source').strip('/') or '.'
            copy = {'component_root': component, 'dialect': job.get('dialect', '')}
            archive = source_archive(snapshot, copy)
            (control / 'job.json').write_text(json.dumps(self._as_built(job, source_notes(snapshot, copy))), encoding='utf-8')
            for path in HARNESS_FILES:
                (control / path.name).write_bytes(path.read_bytes())
            harness = ['python3', '/control/cpp_harness.py', marker, '/control/job.json']
            if archive:
                # The project travels as one archive unpacked into memory: header lookups on a folder shared from the host
                # are about 200 times slower, and a build with many include folders spends minutes on them.
                size = archive.stat().st_size // 2**20 * 2 + 256
                source = ['--tmpfs', f'/source:rw,exec,nosuid,size={size}m,mode=1777',
                          '--mount', f'type=bind,source={archive.parent.resolve()},target=/archive,readonly']
                harness = ['sh', '-c', f'tar -xf /archive/{archive.name} -C /source && exec "$0" "$@"', *harness]
            else:
                source = ['--mount', f'type=bind,source={snapshot.path.resolve()},target=/source,readonly']
            args = run_args(name, memory=f'{2 + WORKERS}g', pids=512 * WORKERS, tmp='rw,exec,nosuid,size=4g', cpus=WORKERS) + [
                '--user', '65534:65534', *source,
                '--mount', f'type=bind,source={control.resolve()},target=/control,readonly', IMAGE, *harness]
            try:
                code, output = command(args, seconds=seconds, limit=limit)
            finally:
                remove('container', name)
        log, separator, payload = output.rpartition(marker)
        if not separator:
            raise ProviderError('The C/C++ test run returned no result.\n' + output[-6000:])
        result = json.loads(payload.strip())
        if result.get('error'):
            raise ProviderError(result['error'][:4000])
        return result

    @staticmethod
    def _as_built(job, notes):
        """The job for the copy that is built: fixed addresses, words of the vendor's compiler, and planted bugs in plain C."""
        dialect = notes.get('dialect') or ''
        words = cpp_dialects.prelude(dialect, job.get('family', 'generic'))
        if notes.get('defines'):
            words += '\n'.join(notes['defines']) + '\n'
        shims = {**({'tf_dialect.h': words} if words else {}), **(job.get('shim_files') or {})}
        job = {**job, 'placed': notes.get('placed') or {}, 'shim_files': shims}
        if job.get('mutants') and (dialect or notes.get('rewritten')):
            job['mutants'] = [{**m, 'content': cpp_dialects.normalize(m['content'], dialect, known=cpp_dialects.constants([m['content']]))} for m in job['mutants']]
        return job

    # ------------------------------------------------------------ preparation

    def _probe(self, snapshot, config, environment, modules, deadline):
        """Check files in groups, so a project of any size is covered; files the time did not reach are left out of the answer."""
        units = []
        for start in range(0, len(modules), 60):
            left = int(deadline - monotonic())
            if start and left < 30:
                break
            job = self._job(config, environment, 'probe', units=[{'module': m} for m in modules[start:start + 60]])
            units += self._run(snapshot, job, seconds=max(60, left))['units']
        return units

    def prepare(self, snapshot, config, policy):
        """Check that each module builds on the host and record its automatic fakes. Missing SDK headers get stand-ins."""
        from .cpp_generation import catalog
        started = monotonic()
        image = self._image()
        modules = [m['id'] for m in catalog(snapshot, config).values()]
        from .cpp_standins import CMSIS_OS, EMPTY_TYPES, ESP_IDF, FREERTOS, NEWLIB_ANSI, STM32_HAL, chip_guard_choice, rtos_or_sdk, standin
        shim_files, status, log, extra_defines = {}, {}, [], []
        root = snapshot.path / config['component_root']
        roots = self._root_settings(root, config)
        environment = {'manifest': {'shim_files': shim_files, 'extra_defines': extra_defines, 'firmware_roots': roots}}
        all_files = walk(root)
        if any('_BEGIN_STD_C' in read(root / f) for f in all_files[:3000] if f.lower().endswith(HEADER_EXT)):
            shim_files['_ansi.h'] = NEWLIB_ANSI
        if any(PurePosixPath(f).name.lower() == 'portmacro.h' and '/portable/' in '/' + f.lower() for f in all_files):
            # FreeRTOS ships one port per CPU and compiler (portable/GCC/ARM_CM4F, ARM_CM23, ...), all assembly for the real
            # chip. The project's FreeRTOS headers are kept; the port becomes the host port, whichever folder comes first.
            from .cpp_standins import FREERTOS_HOST_PORT
            shim_files['portmacro.h'] = FREERTOS_HOST_PORT
            log.append('FreeRTOS runs with its PC port; the project\'s own FreeRTOS headers and settings are used.')
        kconfig = kconfig_header(root, all_files)
        if kconfig:
            # Zephyr and ESP-IDF builds generate these settings from Kconfig; every file sees them, as with the real build.
            shim_files['tf_kconfig.h'] = kconfig
            log.append(f'{kconfig.count(chr(10) + "#define ")} build settings (CONFIG_...) were read from the project\'s Kconfig files.')
        pending = list(modules)
        for round_number in range(6):
            if not pending or monotonic() - started > policy.prepare_seconds:
                break
            report('prepare', f'Checking that {len(pending)} firmware file(s) build on this computer…' if round_number == 0
                   else f'Adding stand-ins for {len(pending)} file(s) that need headers missing from the project…')
            result = {'units': self._probe(snapshot, config, environment, pending, started + policy.prepare_seconds)}
            added, retry = False, []
            for unit in result['units']:
                status[unit['module']] = unit
                for header in unit.get('missing_headers', []):
                    if header not in shim_files and len(shim_files) < 400 and not header.startswith('/'):
                        name = PurePosixPath(header).name
                        if name in ('sdkconfig.h', 'autoconf.h') and 'tf_kconfig.h' in shim_files:
                            built_in = f'/* Tracefold stand-in: {header} holds the project\'s Kconfig settings. */\n#pragma once\n#include "tf_kconfig.h"\n'
                        else:
                            built_in = (standin(header, config['family']) or rtos_or_sdk(header, config['family'])
                                        or self._from_template(snapshot, config, header))
                        if built_in and 'tf_stm32_hal.h' in built_in:
                            shim_files.setdefault('tf_stm32_hal.h', STM32_HAL)
                        if built_in and ('tf_freertos.h' in built_in or 'tf_cmsis_os.h' in built_in):
                            shim_files.setdefault('tf_freertos.h', FREERTOS)
                            if 'tf_cmsis_os.h' in built_in:
                                shim_files.setdefault('tf_cmsis_os.h', CMSIS_OS)
                        if built_in and built_in in ESP_IDF.values():
                            shim_files.setdefault('esp_err.h', ESP_IDF['esp_err.h'])
                        # An SDK header always brings the basic integer and bool types with it; projects rely on that. Every
                        # ESP-IDF header also brings esp_err_t and the IDF version macros.
                        esp = config['family'] == 'esp32'
                        if esp:
                            shim_files.setdefault('esp_err.h', ESP_IDF['esp_err.h'])
                            shim_files.setdefault('esp_idf_version.h', ESP_IDF['esp_idf_version.h'])
                        shim_files[header] = built_in or (f'/* Tracefold stand-in: {header} is not part of the project (SDK or generated file). */\n'
                                                          f'#pragma once\n{EMPTY_TYPES}'
                                                          + ('#include "esp_err.h"\n#include "esp_idf_version.h"\n' if esp else ''))
                        added = True
                if not unit['ok'] and not unit.get('missing_headers'):
                    # In a folder with several firmware projects the choice belongs to the file's own project only.
                    owner = owning_root(unit['module'], list(roots))
                    chosen = roots[owner]['defines'] if owner else extra_defines
                    choice = self._chip_guard(snapshot, config, unit.get('log', ''), chosen + extra_defines, chip_guard_choice)
                    if choice:
                        chosen.append(choice)
                        log.append(f'{choice} was defined{" for " + owner if owner else ""} because a header stops until one of its build '
                                   'options (chip family or interface) is chosen.')
                        added = True
                        retry.append(unit['module'])
            pending = [u['module'] for u in result['units'] if not u['ok'] and u.get('missing_headers')] + retry
            if not added:
                break
        broken = [m for m in modules if m in status and not status[m]['ok']]
        if broken and monotonic() - started < policy.prepare_seconds - 60:
            report('prepare', f'Writing declarations the SDK would provide for {len(broken)} file(s)…')
            from .cpp_generation import stub_headers
            extra = stub_headers(snapshot, config, {m: status[m] for m in broken}, shim_files, policy)
            if extra:
                shim_files.update(extra)
                for unit in self._probe(snapshot, config, environment, broken, started + policy.prepare_seconds):
                    status[unit['module']] = unit
        ready = [m for m in modules if status.get(m, {}).get('ok')]
        unchecked = [m for m in modules if m not in status]
        if unchecked:
            log.append(f'{len(unchecked)} file(s) were not checked because the preparation time ran out.')
        guessed = [m for m in ready if status[m].get('declarations')]
        if guessed:
            log.append(f'{len(guessed)} file(s) use chip names whose vendor header is not in the project; they were declared from how the code uses them.')
        if modules and not ready:
            first = next(iter(status.values()), {})
            raise ProviderError('None of the firmware files could be built on this computer. First problem:\n' + (first.get('log') or '')[-3000:])
        manifest = {'suite_execution_version': 1, 'image': IMAGE, 'harness_sha256': hashlib.sha256(b''.join(f.read_bytes() for f in HARNESS_FILES)).hexdigest(),
                    'shim_files': shim_files, 'extra_defines': extra_defines, 'family': config['family'], 'firmware_roots': roots,
                    'modules': {m: {'ok': bool(status.get(m, {}).get('ok')), 'fakes': status.get(m, {}).get('fakes', {}),
                                    'fakes_header': status.get(m, {}).get('fakes_header', '')[:20000],
                                    'declarations': status.get(m, {}).get('declarations', '')[:60000] if status.get(m, {}).get('ok') else '',
                                    'problem': '' if status.get(m, {}).get('ok') else (status.get(m, {}).get('log') or 'not checked')[-2500:]}
                                for m in modules},
                    'packages': ['Unity', 'GoogleTest', 'FFF', 'AddressSanitizer', 'UndefinedBehaviorSanitizer', 'gcov', 'cppcheck']}
        return {'status': 'ready', 'id': image, 'target': 'docker-cpp', 'base_image': IMAGE, 'source_hash': snapshot.content_hash,
                'profile_inputs_hash': inputs_identity(config), 'manifest': manifest,
                'log': f'{len(ready)} of {len(modules)} firmware files build on the host. ' + ' '.join(log) + (' ' if log else '') +
                       (f'{len(shim_files)} missing SDK header(s) replaced by stand-ins.' if shim_files else ''),
                'dependency_mode': 'pinned toolchain image; no network access during builds or tests'}

    @staticmethod
    def _root_settings(root, config):
        """Per-project defines and header folders when the folder holds several firmware projects (empty otherwise).
        Folders inside another project are left out; folders outside every project (shared code) are kept for all."""
        files = walk(root)
        roots = firmware_roots(root, files)
        if not roots:
            return {}
        everywhere = set(detect_defines(root, files, config['family'])) | set(ide_settings(read_projects(root, files))[0])
        own_choice = [d for d in config['defines'] if d not in everywhere]  # added by the person, so used everywhere

        def inside(folder, project):
            return folder == project or folder.startswith(project + '/')

        settings, ide = {}, read_projects(root, files)
        for project in roots:
            local = [f[len(project) + 1:] for f in files if f.startswith(project + '/')]
            ide_defines, _ = ide_settings(settings_for(project, ide))
            defines = list(dict.fromkeys(ide_defines + detect_defines(root / project, local, config['family']) + own_choice))
            pick = lambda dirs: ([d for d in dirs if inside(d, project)] + [d for d in dirs if not any(inside(d, r) for r in roots)])
            settings[project] = {'defines': defines[:150], 'include_dirs': pick(config['include_dirs']), 'vendor_include_dirs': pick(config['vendor_include_dirs'])}
        return settings

    @staticmethod
    def _from_template(snapshot, config, header):
        """Libraries often ship `x_template.h` (or _example, _sample, _default) for the user to copy as `x.h`. When x.h is
        missing, use the template, as a developer setting the project up would."""
        name = PurePosixPath(header).name
        stem, dot, ext = name.rpartition('.')
        if not dot:
            return None
        candidates = {f'{stem}_{word}.{ext}' for word in ('template', 'example', 'sample', 'default', 'tmpl')} | \
                     {f'{word}_{stem}.{ext}' for word in ('template', 'example', 'sample', 'default')} | \
                     {f'{name}.{word}' for word in ('template', 'example', 'sample', 'in')}
        root = snapshot.path / config['component_root']
        for rel in walk(root):
            if PurePosixPath(rel).name.lower() in {c.lower() for c in candidates} and not is_test_path(rel):
                body = read(root / rel)
                if body:
                    return f'/* Tracefold stand-in: {header} is created from the project template {rel}. */\n' + body
        return None

    @staticmethod
    def _chip_guard(snapshot, config, build_log, chosen, choose):
        """The symbol to define when a project header stops with #error until a chip family is selected."""
        match = re.search(r'(/source/[^:\s]+):(\d+):\d+: error: #error', build_log)
        if not match:
            return None
        prefix = '/source' + ('' if config['component_root'] == '.' else '/' + config['component_root']) + '/'
        if not match.group(1).startswith(prefix):
            return None
        try:
            lines = read(snapshot.path / config['component_root'] / match.group(1)[len(prefix):], 2_000_000).splitlines()
        except (OSError, ProviderError):
            return None
        choice = choose(lines, int(match.group(2)), config['defines'] + chosen)
        return choice if choice and choice not in config['defines'] + chosen else None

    def _check_environment(self, snapshot, config, environment):
        if environment.get('target') != 'docker-cpp' or environment.get('profile_inputs_hash') != inputs_identity(config):
            raise ProviderError('Prepare a compatible environment for this project configuration.')

    # ------------------------------------------------------------ runs

    @staticmethod
    def module_of(content):
        match = re.search(r'tracefold-module:\s*(\S+)', content[:400])
        return match.group(1).rstrip('*/').strip() if match else None

    def _units(self, files, select=None, mutation=None):
        units = {}
        for f in files:
            module = self.module_of(f['content'])
            if not module:
                raise ProviderError(f'{f["path"]} does not name the module it tests.')
            units.setdefault(module, {'module': module, 'tests': []})['tests'].append({'path': f['path'], 'content': f['content']})
        if select:
            names = {s.rpartition('::')[2] for s in select if '::' in s}
            whole = {s for s in select if '::' not in s}
            for unit in units.values():
                if not any(t['path'] in whole for t in unit['tests']):
                    unit['select'] = sorted(names)
        return list(units.values())

    def _results(self, result, origin):
        tests, collected, errors, coverage, findings = [], [], [], {}, []
        for unit in result.get('units', []):
            if not unit['build'].get('ok'):
                errors.append({'detail': f'{unit["module"]} did not build on the host:\n' + compiler_errors(unit['build'].get('log', '')), 'module': unit['module']})
                continue
            for f in unit.get('files', []):
                if not f['ok']:
                    stage = {'test': 'did not compile', 'link': 'did not link'}.get(f.get('stage'), 'failed to build')
                    detail = compiler_errors(f['log'])
                    if f.get('missing'):
                        detail = 'The test uses functions or variables that do not exist: ' + ', '.join(f['missing'][:12]) + '\n' + detail
                    errors.append({'detail': f'{f["path"]} {stage}:\n' + detail, 'path': f['path']})
            for t in unit['tests']:
                detail = t.get('detail', '')
                if t.get('findings'):
                    detail = (detail + '\n' if detail else '') + 'Undefined behaviour noticed: ' + '; '.join(t['findings'][:3])
                    findings += [{'test': t['id'], 'message': m} for m in t['findings']]
                tests.append({'id': t['id'], 'status': t['status'], 'origin': origin, 'detail': detail[-6000:], 'duration': t.get('seconds'),
                              'memory_error': bool(t.get('memory_error')), 'memory_check': t.get('memory_check', 'on' if unit.get('memory_check') else 'off')})
                collected.append(t['id'])
            if unit.get('coverage'):
                coverage[unit['module']] = unit['coverage']
        return tests, collected, errors, coverage, findings

    @staticmethod
    def _coverage(per_module):
        if not per_module:
            return None
        executed = sum(len(c['lines_executed']) for c in per_module.values())
        total = executed + sum(len(c['lines_missing']) for c in per_module.values())
        return {'files': {m: {'lines_executed': c['lines_executed'], 'lines_missing': c['lines_missing'], 'percent': c['percent']} for m, c in per_module.items()},
                'percent_covered_display': str(round(100 * executed / total)) if total else None, 'covered_lines': executed, 'num_statements': total}

    def _existing(self, snapshot, config, environment, policy):
        """The project's own host tests: Unity-style test_<module>.c files, and CTest when the project defines it."""
        from .cpp_generation import catalog
        root = snapshot.path / config['component_root']
        files = walk(root)
        modules = {PurePosixPath(m).stem: m for m in catalog(snapshot, config)}
        units = {}
        for f in files:
            name = PurePosixPath(f).name
            match = re.fullmatch(r'test_?(\w+)\.(c|cpp|cc)', name, re.I) or re.fullmatch(r'(\w+?)_?tests?\.(c|cpp|cc)', name, re.I)
            if not match or not is_test_path(f):
                continue
            module = modules.get(match.group(1)) or modules.get(match.group(1).lower())
            content = read(root / f)
            if module and content and ('TEST_ASSERT' in content or 'TEST(' in content or 'TEST_F(' in content):
                units.setdefault(module, {'module': module, 'tests': []})['tests'].append({'path': f, 'content': content})
        result = {'tests': [], 'collected': [], 'errors': [], 'coverage': {}}
        if units:
            output = self._run(snapshot, self._job(config, environment, 'run', units=list(units.values())), seconds=max(300, policy.run_seconds))
            tests, collected, errors, coverage, _ = self._results(output, 'existing')
            result.update(tests=tests, collected=collected, errors=errors, coverage=coverage)
        has_ctest = (root / 'CMakeLists.txt').is_file() and re.search(r'\b(enable_testing|add_test|gtest_discover_tests)\s*\(', read(root / 'CMakeLists.txt'))
        if has_ctest and not units:
            output = self._run(snapshot, self._job(config, environment, 'existing'), seconds=max(600, policy.run_seconds))
            result['tests'] += output.get('tests', [])
            result['collected'] += output.get('collected', [])
            result['errors'] += output.get('collection_errors', []) if not output.get('tests') else []
        return result

    def execute(self, snapshot, config, environment, policy):
        self._check_environment(snapshot, config, environment)
        existing = self._existing(snapshot, config, environment, policy)
        result = {'collected': existing['collected'], 'tests': existing['tests'], 'collection_errors': existing['errors'],
                  'exit_code': 2 if existing['errors'] else (1 if any(t['status'] == 'failed' for t in existing['tests']) else 0),
                  'inventory_matches': True, 'coverage': self._coverage(existing['coverage']),
                  'execution_mode': 'host build of each firmware module in a network-less container'}
        raw = json.dumps(result).encode()
        return {**result, 'log': 'Project tests built and run on the host.',
                'artifacts': [{'media_type': 'application/json', 'name': 'native-test-evidence.json', 'sha256': hashlib.sha256(raw).hexdigest(), 'content': raw.decode()}]}

    def execute_suite(self, snapshot, config, environment, suite, policy):
        self._check_environment(snapshot, config, environment)
        self.validate_suite_target(config, suite)
        from .cpp_generation import validate_proposal
        verified = validate_proposal(snapshot, config, {'files': suite['files'], 'metadata': suite['metadata']}, suite['id'], approved=True)
        if verified['files'] != suite['files']:
            raise ProviderError('Approved file identity changed; execution was blocked.')
        existing = self._existing(snapshot, config, environment, policy)
        report('run', 'Building and running the approved tests…')
        output = self._run(snapshot, self._job(config, environment, 'run', units=self._units(suite['files'])), seconds=max(600, policy.run_seconds, 10 * len(suite['files'])))
        tests, collected, errors, coverage, findings = self._results(output, 'generated')
        try:
            analysis = self._run(snapshot, self._job(config, environment, 'analyze', units=[{'module': u['module']} for u in self._units(suite['files'])]), seconds=180)
            static = analysis.get('findings', [])
        except ProviderError:
            static = []
        for unit in output.get('units', []):
            for item in (unit.get('chip_numbers') or {}).get('different', []):
                static.insert(0, {'path': unit['module'], 'line': 0, 'severity': 'error', 'id': 'chipNumberSize',
                                  'message': f'{item["test"].rpartition("::")[2]} passes on a PC but not with the 2-byte int of this chip ({item["detail"]}). A calculation probably '
                                             'overflows there: check for a multiplication, shift or sum that needs a cast to uint32_t.'})
        all_tests = existing['tests'] + tests
        statuses = ['passed', 'failed', 'error', 'skipped', 'xfailed', 'xpassed', 'not_run']
        groups = {label: {'total': sum(t.get('origin') == label for t in all_tests), **{s: sum(t.get('origin') == label and t['status'] == s for t in all_tests) for s in statuses}}
                  for label in ['existing', 'generated']}
        errors_all = existing['errors'] + errors
        if not collected:
            errors_all.append({'detail': 'No approved test could be built and run.'})
        exit_code = 2 if errors_all else 1 if any(t['status'] == 'failed' for t in all_tests) else 0
        result = {'exit_code': exit_code, 'collected': existing['collected'] + collected, 'tests': all_tests, 'collection_errors': errors_all,
                  'groups': groups, 'baseline_empty': not existing['collected'], 'inventory_matches': True,
                  'coverage': self._coverage(coverage), 'findings': {'undefined_behaviour': findings[:100], 'static_analysis': static[:100]},
                  'execution_mode': 'host build per module with automatic hardware fakes, memory checking and one process per test'}
        raw = json.dumps(result).encode()
        return {**result, 'log': 'Approved tests built and run on the host in a network-less container.',
                'artifacts': [{'media_type': 'application/json', 'name': 'suite-native-evidence.json', 'sha256': hashlib.sha256(raw).hexdigest(), 'content': raw.decode()}]}

    def _trial(self, snapshot, config, environment, files, key, policy, mutation=None, select=None):
        """Run draft files before review. Returns per-test results by name, build problems and coverage."""
        job = self._job(config, environment, 'run', units=self._units(files, select))
        output = self._run(snapshot, job, seconds=max(300, policy.run_seconds))
        tests, _, errors, coverage, _ = self._results(output, 'generated')
        problems = {e.get('path') or e.get('module'): e['detail'] for e in errors}
        return {'results': {t['id'].rpartition('::')[2]: {'status': t['status'], 'detail': t['detail'], 'memory_error': t['memory_error']} for t in tests},
                'collection_error': '\n'.join(problems.values())[-8000:] if problems else None, 'file_errors': problems,
                'coverage': self._coverage(coverage), 'fakes': {u['module']: u['build'].get('fakes') for u in output.get('units', [])}}

    # ------------------------------------------------------------ suites

    def generation_context(self, snapshot, config, environment):
        from .cpp_generation import generation_context
        return generation_context(snapshot, config, environment)

    def generate_suite(self, snapshot, config, environment, request, key, policy):
        from .cpp_generation import generate
        self._check_environment(snapshot, config, environment)
        return generate(snapshot, config, environment, request, key, policy,
                        trial=lambda files, select=None: self._trial(snapshot, config, environment, files, key, policy, select=select),
                        tracer=lambda files, failing: self._trace(snapshot, config, environment, files, failing),
                        probe=lambda files, module, state: self._gaps(snapshot, config, environment, files, module, key, policy, state))

    def review_suite(self, snapshot, config, environment, suite, rejected, corrections, policy):
        from .cpp_generation import review
        return review(snapshot, config, environment, suite, rejected, corrections, policy,
                      trial=lambda files, select=None: self._trial(snapshot, config, environment, files, suite['id'], policy, select=select),
                      tracer=lambda files, failing: self._trace(snapshot, config, environment, files, failing),
                      probe=lambda files, module, state: self._gaps(snapshot, config, environment, files, module, suite['id'], policy, state))

    def edited_metadata(self, suite, files):
        """After an edit by hand nothing is run, so the page says which numbers are from before the edit."""
        from .cpp_completion import refresh
        before = {f['path']: f['content'].rstrip() for f in suite['files']}
        after = {f.get('path'): str(f.get('content', '')).rstrip() for f in files if isinstance(f, dict)}
        touched = {self.module_of(before.get(p) or after[p]) for p in {*before, *after} if before.get(p) != after.get(p)}
        return refresh(suite['metadata'], [{'path': p, 'content': c} for p, c in after.items()], touched, {}, None, 'Its test was removed by hand.')

    def strengthen_suite(self, snapshot, config, environment, suite, strength, policy, key):
        from .cpp_generation import strengthen
        return strengthen(snapshot, config, environment, suite, strength, policy, key,
                          trial=lambda files, select=None: self._trial(snapshot, config, environment, files, suite['id'], policy, select=select),
                          tracer=lambda files, failing: self._trace(snapshot, config, environment, files, failing),
                          probe=lambda files, module, state: self._gaps(snapshot, config, environment, files, module, suite['id'], policy, state))

    def validate_suite(self, snapshot, config, proposal, key):
        from .cpp_generation import validate_proposal
        return validate_proposal(snapshot, config, proposal, key)

    def validate_suite_target(self, config, suite):
        if config['component_root'] != suite['metadata']['component_root']:
            raise ProviderError('Use the same component root when rerunning this approved suite.')

    def _trace(self, snapshot, config, environment, files, failing):
        """What each failing test really executed, line by line with variable values (ground truth for the judge)."""
        traces = {}
        for f in files:
            names = [item['test'] for item in failing if item['path'] == f['path']][:8]
            if not names:
                continue
            try:
                job = self._job(config, environment, 'trace', units=self._units([f]), trace=names, memory_check=False)
                traces.update(self._run(snapshot, job, seconds=240).get('traces', {}))
            except (ProviderError, ValueError):
                continue
        return traces

    def triage(self, snapshot, config, environment, files, failures, policy):
        from .cpp_generation import source_context
        from .python_quality import triage
        items = []
        for test in failures:
            path, _, name = test['id'].rpartition('::')
            items.append({'test': name, 'path': path, 'detail': test.get('detail', '')})
        modules = {self.module_of(f['content']) for f in files if any(f['path'] == i['path'] for i in items)}
        generated = [f for f in files if any(f['path'] == i['path'] for i in items)]
        traces = self._trace(snapshot, config, environment, generated, items) if generated else {}
        from .cpp_generation import C_JUDGE, comment_text, ground_verdicts, keep_system_rules
        result = triage(source_context(snapshot, config, [m for m in modules if m]), files, items, policy.generation_seconds, traces, reasoned=True, guidance=C_JUDGE)
        result['items'] = ground_verdicts(result['items'], comment_text(snapshot, config, [m for m in modules if m]))
        for f in files:
            keep_system_rules([i for i in result['items'] if any(x['test'] == i.get('test') and x['path'] == f['path'] for x in items)], f['content'])
        return result

    def _plant(self, snapshot, config, environment, units, passing, plan, policy):
        """Build and run the tests once per planted mistake; returns the positions in plan that a test caught."""
        from .cpp_mutation import apply
        mutant_list = [{'id': str(i), 'path': path, 'content': apply(source, m)} for i, (path, source, m) in enumerate(plan)]
        job = self._job(config, environment, 'mutate', units=units, mutants=mutant_list, passing={unit['module']: sorted(passing) for unit in units})
        output = self._run(snapshot, job, seconds=max(900, policy.run_seconds, 15 * len(plan)), limit=8_000_000)
        return {int(m['id']) for m in output.get('mutants', []) if m['caught']}

    def _gaps(self, snapshot, config, environment, files, module, key, policy, state):
        """What the tests of one firmware file leave open: lines never run, and planted mistakes on the other lines that no test
        notices. state remembers the mistakes already caught, so later rounds only try the rest; plant=False leaves them out."""
        from .cpp_mutation import mutants
        base = self._trial(snapshot, config, environment, files, key, policy)
        coverage = (base.get('coverage') or {}).get('files', {}).get(module)
        if not coverage:
            raise ProviderError((base.get('collection_error') or 'No line coverage was recorded.')[:300])
        source = read(snapshot.path / config['component_root'] / module)
        executed, caught = set(coverage['lines_executed']), state.setdefault('caught', set())
        passing = {name for name, result in base['results'].items() if result['status'] == 'passed'}
        if not passing or not state.get('plant', True):
            return {'lines': coverage['lines_missing'], 'changes': None, 'note': '' if passing else 'no test passes on this code, so small planted mistakes were not tried'}
        found = [{**m, 'id': f"{m['line']}:{m['col']}:{m['new']}", 'change': m['what']} for m in mutants(source, set(range(1, len(source.splitlines()) + 1)), MISTAKES_PER_FILE)]
        plan = [m for m in found if m['line'] in executed and m['id'] not in caught]
        if plan:
            hit = self._plant(snapshot, config, environment, self._units(files), passing, [(module, source, m) for m in plan], policy)
            caught |= {plan[i]['id'] for i in hit}
        return {'lines': coverage['lines_missing'], 'changes': [m for m in plan if m['id'] not in caught]}

    def measure_strength(self, snapshot, config, environment, suite, policy):
        """Plant one small bug at a time in executed firmware lines and count how many the tests catch."""
        from .cpp_mutation import mutants, plain
        self._check_environment(snapshot, config, environment)
        report('strength', 'Running the tests on your unchanged code…')
        base = self._trial(snapshot, config, environment, suite['files'], suite['id'], policy)
        passing = {name for name, result in base['results'].items() if result['status'] == 'passed'}
        if not passing:
            raise ProviderError('No test passes on the current code, so there is nothing to measure. Review the failures first.')
        files_cov = (base.get('coverage') or {}).get('files', {})
        root = snapshot.path / config['component_root']
        units = self._units(suite['files'])
        targets = [u['module'] for u in units if (root / u['module']).is_file()]
        plan, unreached = [], []
        per_module = max(10, 80 // max(1, len(targets)))
        for path in targets:
            source = read(root / path)
            executed = set(files_cov.get(path, {}).get('lines_executed', []))
            everywhere = mutants(source, set(range(1, len(source.splitlines()) + 1)), per_module)
            plan += [(path, source, m) for m in everywhere if m['line'] in executed]
            unreached += [(path, m) for m in everywhere if m['line'] not in executed]
        plan = plan[:80]
        if not plan:
            raise ProviderError('The tests do not run any of the firmware code they target, so nothing could be measured.')
        survivors = [{'path': p, 'line': m['line'], 'code': m['code'], 'change': m['what'] + ' (no test runs this line)', 'explanation': plain(m, p), 'unreached': True}
                     for p, m in unreached]
        report('strength', f'Planting {len(plan)} small bugs, one at a time, to see if the tests notice…', 0, len(plan))
        caught_ids = self._plant(snapshot, config, environment, units, passing, plan, policy)
        caught = 0
        for index, (path, source, mutant) in enumerate(plan):
            if index in caught_ids:
                caught += 1
            else:
                survivors.append({'path': path, 'line': mutant['line'], 'code': mutant['code'], 'change': mutant['what'], 'explanation': plain(mutant, path)})
        missing = {path: files_cov.get(path, {}).get('lines_missing', [])[:200] for path in targets if files_cov.get(path, {}).get('lines_missing')}
        total = len(plan) + len(unreached)
        return {'caught': caught, 'total': total, 'score': round(100 * caught / total), 'survivors': survivors, 'missing_lines': missing,
                'unreached': len(unreached), 'line_coverage': (base.get('coverage') or {}).get('percent_covered_display'),
                'modules': targets, 'tests_used': sorted(passing)}
