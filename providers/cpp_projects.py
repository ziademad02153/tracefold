"""Reads the build settings that embedded IDEs keep in their own project files.

Appliance firmware is usually built with Keil, IAR, STM32CubeIDE, e2 studio, Code Composer, MPLAB X, CS+, STVD, Microchip
Studio or Segger Embedded Studio, not with a Makefile. Their project files say which chip the code is for, which symbols
are defined, which header folders are searched (and in which order) and how the compiler treats plain `char` and enums.

Standard library only. A file that cannot be understood is skipped: these settings improve a build, they never block it.
"""
import json
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree

SIZE_LIMIT = 20_000_000


@dataclass
class BuildProject:
    folder: str            # folder of the project file, relative to the repository
    file: str
    tool: str              # as a person would name it: 'Keil', 'IAR', 'STM32CubeIDE' ...
    compiler: str          # c51, armcc, iar-arm, iar-stm8, cosmic, ccrl ... ('' when the file does not say)
    chip: str = ''
    defines: list = field(default_factory=list)
    include_dirs: list = field(default_factory=list)   # existing folders, in search order
    sources: list = field(default_factory=list)        # existing files that belong to the project
    char: str = ''         # 'signed', 'unsigned' or '' (the compiler's own default)
    enums: str = ''        # 'short', 'int' or ''


# ---------------------------------------------------------------- shared helpers

class Folder:
    """Finds paths written on Windows ('..\\Inc', any letter case) in a repository that may live on Linux."""

    def __init__(self, files):
        self.files = {f.lower(): f for f in files}
        self.dirs = {}
        for f in files:
            for parent in PurePosixPath(f).parents:
                self.dirs.setdefault(str(parent).lower(), str(parent))

    @staticmethod
    def join(base, written):
        """base + written as a clean repository path, or None when it leaves the repository or is absolute."""
        written = written.strip().strip('"').replace('\\', '/').strip()
        if not written or re.match(r'^(?:[A-Za-z]:|/)', written) or '$' in written or '%' in written:
            return None
        parts = [p for p in base.split('/') if p not in ('', '.')]
        for part in written.split('/'):
            if part in ('', '.'):
                continue
            if part == '..':
                if not parts:
                    return None
                parts.pop()
            else:
                parts.append(part)
        return '/'.join(parts) or '.'

    def folder(self, bases, written):
        for base in bases:
            path = self.join(base, written)
            if path is not None and path.lower() in self.dirs:
                return self.dirs[path.lower()]
        return None

    def file(self, bases, written):
        for base in bases:
            path = self.join(base, written)
            if path is not None and path.lower() in self.files:
                return self.files[path.lower()]
        return None


def _xml(path):
    try:
        if path.stat().st_size > SIZE_LIMIT:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if re.search(rb'<!\s*(?:DOCTYPE|ENTITY)', data[:20000], re.I):
        return None  # project files never declare entities; refusing them avoids expansion tricks
    try:
        return ElementTree.fromstring(data)
    except (ElementTree.ParseError, ValueError, LookupError):
        return None


def _text(node, name):
    found = node.find('.//' + name) if node is not None else None
    return (found.text or '').strip() if found is not None and found.text else ''


def _split(text, separators=';,\n'):
    """'A,B=1;C' -> symbols; commas inside parentheses or quotes stay."""
    out, current, depth, quote = [], '', 0, ''
    for ch in text:
        if quote:
            quote = '' if ch == quote else quote
        elif ch in '"\'':
            quote = ch
        elif ch in '([':
            depth += 1
        elif ch in ')]':
            depth -= 1
        if ch in separators and not quote and depth <= 0:
            out.append(current)
            current = ''
        else:
            current += ch
    out.append(current)
    return [item.strip() for item in out if item.strip()]


def _symbol(text):
    """One preprocessor symbol as NAME or NAME=value, whatever quoting the IDE used. None when it is not one."""
    text = text.strip().strip('"').replace('\\"', '"').strip()
    text = re.sub(r'^-D\s*', '', text)
    match = re.fullmatch(r'([A-Za-z_]\w*)(?:\s*=\s*(.*))?', text, re.S)
    if not match:
        # Keil also accepts NAME VALUE separated by a space.
        match = re.fullmatch(r'([A-Za-z_]\w*)\s+([\w.+-]+)', text)
        if not match:
            return None
    name, value = match.group(1), match.group(2)
    return name if value is None else f'{name}={value.strip()}'


def _symbols(items):
    return list(dict.fromkeys(s for s in (_symbol(i) for i in items) if s))


def _project(root, name, tool, compiler, places, bases, chip='', defines=(), includes=(), sources=(), char='', enums=''):
    folders, files = [], []
    for written in includes:
        found = places.folder(bases, written)
        if found and found not in folders:
            folders.append(found)
    for written in sources:
        found = places.file(bases, written)
        if found and found not in files:
            files.append(found)
    folder = str(PurePosixPath(name).parent)
    return BuildProject(folder, name, tool, compiler, chip.strip(), _symbols(defines), folders, files, char, enums)


# ---------------------------------------------------------------- one reader per IDE

def _keil(root, name, places):
    tree = _xml(root / name)
    target = tree.find('.//Target') if tree is not None else None
    if target is None:
        return None
    base = [str(PurePosixPath(name).parent)]
    arm = target.find('.//TargetArmAds/Cads')
    c51 = target.find('.//Target51/C51')
    c251 = target.find('.//Target251/C251')
    c166 = target.find('.//Target166/C166')
    settings = next((n for n in (arm, c51, c251, c166) if n is not None), None)
    compiler = 'armcc' if arm is not None else 'c51' if c51 is not None else 'c251' if c251 is not None else 'c166' if c166 is not None else ''
    controls = settings.find('.//VariousControls') if settings is not None else None
    char = enums = ''
    if arm is not None:
        char = 'signed' if _text(arm, 'PlainCh') == '1' else 'unsigned'
        if _text(target, 'uAC6') == '1':
            enums = 'short' if _text(arm, 'vShortEn') == '1' else 'int'
            compiler = 'armclang'
        else:
            enums = 'int' if _text(arm, 'EnumInt') == '1' else 'short'
    return _project(root, name, 'Keil', compiler, places, base, _text(target, 'Device'), _split(_text(controls, 'Define')),
                    _split(_text(controls, 'IncludePath'), ';'), [f.text or '' for f in target.iter('FilePath')], char, enums)


IAR_COMPILERS = {'ICCARM': 'iar-arm', 'ICCSTM8': 'iar-stm8', 'ICCRL78': 'iar-rl78', 'ICC430': 'iar-430', 'ICCAVR': 'iar-avr',
                 'ICC8051': 'iar-8051', 'ICCRX': 'iar-rx', 'ICCRH850': 'iar-rh850', 'ICCRISCV': 'iar-riscv', 'ICC78K': 'iar-78k'}


def _iar(root, name, places):
    tree = _xml(root / name)
    if tree is None or tree.find('configuration') is None:
        return None
    best = None
    for configuration in tree.findall('configuration'):
        options, compiler, chip = {}, '', ''
        for settings in configuration.findall('settings'):
            kind = _text(settings, 'name')
            for option in settings.iter('option'):
                key = _text(option, 'name')
                values = [(s.text or '').strip() for s in option.findall('state') if (s.text or '').strip()]
                if kind in IAR_COMPILERS:
                    options[key] = values
                    compiler = IAR_COMPILERS[kind]
                elif kind == 'General' and values and re.search(r'chip|device|OGChipSelect|GenDeviceSelect|OGCoreOrChip', key, re.I):
                    for value in values:
                        label = re.split(r'[\t ]', value)[0]
                        if re.search(r'[A-Za-z]\w*\d', label) and len(label) > len(chip):
                            chip = label
        if best is None or len(options.get('CCDefines', [])) > len(best[0].get('CCDefines', [])):
            best = (options, compiler, chip)
    options, compiler, chip = best
    base = [str(PurePosixPath(name).parent)]
    clean = lambda text: re.sub(r'^\$PROJ_DIR\$[\\/]?', './', text)
    includes = [clean(v) for key in ('CCIncludePath2', 'CCIncludePath', 'newCCIncludePaths', 'CCIncludePaths') for v in options.get(key, [])]
    plain = (options.get('CCSignedPlainChar') or options.get('CCCharIs') or options.get('IccCharIs') or [''])[0]
    sources = [clean(_text(f, 'name')) for f in tree.iter('file')]
    return _project(root, name, 'IAR', compiler, places, base, chip, options.get('CCDefines', []), includes, sources,
                    {'0': 'signed', '1': 'unsigned'}.get(plain, ''))


ECLIPSE_TOOLS = (('com.st.stm32cube', 'STM32CubeIDE', 'arm-gcc'), ('com.renesas.cdt', 'e2 studio', ''), ('com.ti.ccstudio', 'Code Composer Studio', ''),
                 ('com.freescale', 'CodeWarrior', ''), ('com.crt.advproject', 'MCUXpresso', 'arm-gcc'), ('com.nxp', 'MCUXpresso', 'arm-gcc'),
                 ('fr.ac6', 'System Workbench', 'arm-gcc'), ('com.atollic', 'TrueSTUDIO', 'arm-gcc'), ('ilg.gnuarmeclipse', 'Eclipse (GNU MCU)', 'arm-gcc'),
                 ('com.silabs', 'Simplicity Studio', ''), ('com.cypress', 'PSoC / ModusToolbox', ''), ('com.infineon.dave', 'DAVE', 'arm-gcc'),
                 ('org.eclipse.cdt', 'Eclipse CDT', ''))


def _eclipse(root, name, places):
    tree = _xml(root / name)
    if tree is None:
        return None
    folder = str(PurePosixPath(name).parent)
    configurations = [c for c in tree.iter('cconfiguration')] or [tree]
    best = None
    for configuration in configurations:
        defines, includes, chip, kind = [], [], '', ''
        for option in configuration.iter('option'):
            super_class = (option.get('superClass') or '') + ' ' + (option.get('id') or '')
            value_type = option.get('valueType') or ''
            if re.search(r'assembler|\.asm\b|\.as\.|linker|librarian', super_class, re.I):
                continue
            values = [(v.get('value') or '') for v in option.findall('listOptionValue')]
            if value_type == 'definedSymbols' or re.search(r'defin(?:e|ed)?s?ymbols?|macroDefine|\.DEFINE\b|preprocessor\.def', super_class, re.I):
                defines += values
            elif value_type == 'includePath' or re.search(r'include\.?(?:paths?|file|dir)|INCLUDE_PATH', super_class, re.I):
                includes += values
            elif re.search(r'target_mcu|\.mcu\b|deviceName|device\.name|DEVICE_CONFIGURATION_ID|targetDevice', super_class, re.I) and option.get('value') and not chip:
                chip = option.get('value')
            elif re.search(r'OPT_TAGS|DEVICE_CONFIGURATION_ID', super_class) and not chip:
                found = [v.split('=', 1)[1] for v in values if v.startswith('DEVICE_CONFIGURATION_ID=')]
                chip = found[0] if found else ''
            kind = kind or super_class
        if best is None or len(defines) > len(best[0]):
            best = (defines, includes, chip)
    defines, includes, chip = best
    raw = ElementTree.tostring(tree, encoding='unicode')[:400000]
    tool, compiler = next(((label, comp) for key, label, comp in ECLIPSE_TOOLS if key in raw), ('Eclipse', ''))
    if tool == 'e2 studio':
        compiler = 'ccrx' if re.search(r'\.rx\.', raw) and 'gnu' not in raw.lower()[:200000] else 'ccrl' if re.search(r'\.rl78\.', raw) and 'GNU' not in raw[:200000] else ''
    if tool == 'Code Composer Studio':
        compiler = 'ti-430' if re.search(r'MSP430', raw) else 'ti-c2000' if re.search(r'C2000', raw) else 'ti-arm' if re.search(r'TMS470|ARM', raw) else ''
    if tool == 'CodeWarrior':
        compiler = 'codewarrior-s08' if re.search(r'hc08|HCS08|rs08', raw, re.I) else ''
    if not defines and not includes and not chip:
        return None

    def clean(value):
        value = value.strip().strip('"').replace('&quot;', '')
        value = re.sub(r'\$\{workspace_loc:/?(?:\$\{ProjName\}|[^/}]*)/?([^}]*)\}', r'\1', value)
        value = re.sub(r'\$\{(?:ProjDirPath|PROJECT_ROOT|PROJECT_LOC|project_loc|CWD:|MCU_PROJECT)\}[\\/]?', './', value)
        return value or '.'

    # Relative paths start from the build folder (Debug, Release), a level below the project; "${...}" ones from the project.
    bases = [folder + '/Debug' if folder != '.' else 'Debug', folder]
    return _project(root, name, tool, compiler, places, bases, chip, defines, [clean(v) for v in includes])


def _mplab(root, name, places):
    tree = _xml(root / name)
    if tree is None or tree.tag != 'configurationDescriptor':
        return None
    folder = str(PurePosixPath(name).parent.parent)  # nbproject/configurations.xml describes the folder above
    best = None
    for conf in tree.iter('conf'):
        defines, includes = [], []
        for prop in conf.iter('property'):
            key, value = prop.get('key') or '', prop.get('value') or ''
            if key in ('define-macros', 'preprocessor-macros'):
                defines += _split(value)
            elif key in ('extra-include-directories', 'extra-include-directories-for-preprocessor'):
                includes += _split(value, ';')
        chip = _text(conf, 'targetDevice')
        tool = _text(conf, 'languageToolchain')
        if best is None or len(defines) + len(includes) > len(best[0]) + len(best[1]):
            best = (defines, includes, chip, tool)
    if best is None:
        return None
    defines, includes, chip, tool = best
    compiler = {'XC8': 'xc8', 'XC16': 'xc16', 'XC32': 'xc32', 'XC-DSC': 'xc16', 'HI-TECH-PICC': 'xc8', 'C18': 'c18', 'C30': 'xc16', 'C32': 'xc32'}.get(tool, tool.lower())
    return _project(root, name, 'MPLAB X', compiler, places, [folder], chip, defines, includes, [i.text or '' for i in tree.iter('itemPath')])


def _csplus(root, name, places):
    """Renesas CS+ keeps lists as repeated elements such as <COptionD-0> and <COptionI-0>."""
    tree = _xml(root / name)
    if tree is None:
        return None
    defines, includes, sources, chip, tags = [], [], [], '', set()
    for node in tree.iter():
        text = (node.text or '').strip()
        tags.add(node.tag)
        if not text:
            continue
        if re.fullmatch(r'COptionD-\d+|DefineMacro-\d+|.*DefinedMacro.*', node.tag):
            defines += _split(text, '\n;')
        elif re.fullmatch(r'COptionI-\d+|AdditionalIncludePaths-\d+|.*IncludePath.*', node.tag):
            includes += _split(text, '\n;')
        elif node.tag == 'RelativePath' and text.lower().endswith(('.c', '.cpp')):
            sources.append(text)
        elif node.tag in ('DeviceName', 'ProductName', 'Microcontroller') and not chip:
            chip = text
    raw = ElementTree.tostring(tree, encoding='unicode')
    if not chip:
        match = re.search(r'\bR5F[0-9A-Z]{6,}', raw)
        chip = match.group(0) if match else ''
    compiler = 'ccrx' if re.search(r'CC-?RX', raw) else 'ca78k0r' if re.search(r'CA78K0R', raw) else 'ccrl' if re.search(r'CC-?RL', raw) else ''
    return _project(root, name, 'CS+', compiler, places, [str(PurePosixPath(name).parent)], chip, defines, includes, sources)


def _stvd(root, name, places):
    """ST Visual Develop (.stp): an INI file whose strings hold the command lines of the Cosmic or Raisonance compiler."""
    try:
        text = (root / name).read_text(encoding='latin-1')
    except OSError:
        return None
    commands = [line for line in text.splitlines() if re.search(r'cxstm8|cxst7|rcstm8', line, re.I)]
    if 'ProjectType' not in text and not commands:
        return None
    joined = ' '.join(commands)
    defines = re.findall(r'(?<!\S)[-+]d\s*"?([A-Za-z_]\w*(?:=[^\s"]+)?)', joined) + re.findall(r'\bDF\(([^)]*)\)', joined)
    includes = re.findall(r'(?<!\S)-i\s*"?([^\s"]+)', joined)
    chip = re.search(r'\bSTM8[A-Z0-9]{4,}', text, re.I)
    sources = re.findall(r'^PathName=(.+)$', text, re.M) + re.findall(r'^String\.\d+\.\d+=([^\n]*\.c)\s*$', text, re.M | re.I)
    compiler = 'raisonance' if re.search(r'rcstm8|Raisonance', text, re.I) else 'cosmic'
    return _project(root, name, 'STVD', compiler, places, [str(PurePosixPath(name).parent)], chip.group(0) if chip else '', defines, includes, sources)


def _microchip_studio(root, name, places):
    tree = _xml(root / name)
    if tree is None:
        return None
    local = lambda node: node.tag.rsplit('}', 1)[-1]
    defines, includes, sources, chip, char, enums = [], [], [], '', '', ''
    for node in tree.iter():
        tag = local(node)
        if tag == 'avrdevice' and not chip:
            chip = (node.text or '').strip()
        elif tag.endswith('compiler.symbols.DefSymbols') and not defines:
            defines = [(v.text or '') for v in node.iter() if local(v) == 'Value']
        elif tag.endswith('compiler.directories.IncludePaths') and not includes:
            includes = [(v.text or '') for v in node.iter() if local(v) == 'Value']
        elif tag == 'Compile' and node.get('Include'):
            sources.append(node.get('Include'))
        elif tag.endswith('general.ChangeDefaultCharTypeUnsigned') and (node.text or '').strip().lower() == 'true':
            char = 'unsigned'
        elif tag.endswith('general.AllocateBytesNeededForEnum') and (node.text or '').strip().lower() == 'true':
            enums = 'short'
    # Paths start from the build folder (Debug, Release); an ASF path may be written from there as ../src.
    folder = str(PurePosixPath(name).parent)
    return _project(root, name, 'Microchip Studio', 'avr-gcc' if name.lower().endswith(('.cproj', '.cppproj')) and re.match(r'at(?:mega|tiny|x)', chip, re.I) else '',
                    places, [folder + '/Debug' if folder != '.' else 'Debug', folder], chip, defines, includes, sources, char, enums)


def _segger(root, name, places):
    tree = _xml(root / name)
    if tree is None:
        return None
    defines, includes, chip = [], [], ''
    for node in tree.iter('configuration'):
        defines += _split(node.get('c_preprocessor_definitions') or '')
        includes += _split(node.get('c_user_include_directories') or '', ';')
        chip = chip or (node.get('arm_target_device_name') or '')
    sources = [n.get('file_name') or '' for n in tree.iter('file')]
    return _project(root, name, 'Segger Embedded Studio', 'arm-gcc', places, [str(PurePosixPath(name).parent)], chip, defines, includes, sources)


def _psoc(root, name, places):
    tree = _xml(root / name)
    if tree is None:
        return None
    defines, includes = [], []
    for node in tree.iter():
        key, value = node.get('name') or '', node.get('value') or ''
        if 'Preprocessor Definitions' in key:
            defines += _split(value)
        elif 'Additional Include Directories' in key:
            includes += _split(value, ';')
    sources = [n.get('persistent') or '' for n in tree.iter() if (n.get('persistent') or '').lower().endswith(('.c', '.h'))]
    return _project(root, name, 'PSoC Creator', 'arm-gcc', places, [str(PurePosixPath(name).parent)], '', defines, includes, sources)


def _commands(root, name, places):
    """compile_commands.json: the exact compiler command of every file, written by CMake, Bear and others."""
    try:
        if (root / name).stat().st_size > SIZE_LIMIT:
            return None
        entries = json.loads((root / name).read_text(encoding='utf-8', errors='replace'))
    except (OSError, ValueError):
        return None
    if not isinstance(entries, list):
        return None
    defines, includes, sources, char, enums = [], [], [], '', ''
    here = str(PurePosixPath(name).parent)
    tails = {}

    def local(path, directory):
        """Absolute paths of the author's computer are matched by their longest ending that exists in the repository."""
        path = path.strip('"').replace('\\', '/')
        if not re.match(r'^(?:[A-Za-z]:|/)', path):
            path = directory.replace('\\', '/').rstrip('/') + '/' + path if directory else path
        if path in tails:
            return tails[path]
        parts = [p for p in path.split('/') if p not in ('', '.')]
        clean = []
        for part in parts:
            if part == '..' and clean:
                clean.pop()
            elif part != '..':
                clean.append(part)
        tails[path] = next(('/'.join(clean[i:]) for i in range(len(clean)) if '/'.join(clean[i:]).lower() in places.dirs
                            or '/'.join(clean[i:]).lower() in places.files), None)
        return tails[path]

    for entry in entries[:5000]:
        if not isinstance(entry, dict):
            continue
        words = entry.get('arguments') or re.findall(r'(?:[^\s"]+|"[^"]*")+', entry.get('command') or '')
        directory = str(entry.get('directory') or '')
        position = 0
        while position < len(words):
            word = str(words[position])
            following = str(words[position + 1]) if position + 1 < len(words) else ''
            if word.startswith('-D'):
                defines.append(word[2:] or following)
            elif word.startswith(('-I', '/I')):
                found = local(word[2:] or following, directory)
                if found:
                    includes.append(found)
            elif word in ('-isystem', '-iquote', '-idirafter'):
                found = local(following, directory)
                if found:
                    includes.append(found)
            elif word in ('-funsigned-char', '-fsigned-char'):
                char = 'unsigned' if 'unsigned' in word else 'signed'
            elif word in ('-fshort-enums', '-fno-short-enums'):
                enums = 'int' if 'no' in word else 'short'
            position += 1
        found = local(str(entry.get('file') or ''), directory)
        if found:
            sources.append(found)
    folders = list(dict.fromkeys(i for i in includes if i.lower() in places.dirs))
    return BuildProject(here, name, 'compile_commands.json', '', '', _symbols(dict.fromkeys(defines)), folders,
                        [s for s in dict.fromkeys(sources) if s.lower() in places.files], char, enums)


def _vscode(root, name, places):
    """.vscode/c_cpp_properties.json, kept by the editor for code completion."""
    try:
        text = (root / name).read_text(encoding='utf-8', errors='replace')
        data = json.loads(re.sub(r',(\s*[}\]])', r'\1', re.sub(r'^\s*//.*$', '', text, flags=re.M)))
        settings = max((c for c in data.get('configurations', []) if isinstance(c, dict)), key=lambda c: len(c.get('defines') or []), default=None)
    except (OSError, ValueError, AttributeError):
        return None
    if not settings:
        return None
    folder = str(PurePosixPath(name).parent.parent)
    includes = [re.sub(r'^\$\{workspaceFolder\}[\\/]?', './', str(i)).rstrip('*').rstrip('/') or '.' for i in settings.get('includePath') or []]
    found = _project(root, name, 'VS Code', '', places, [folder], '', [str(d) for d in settings.get('defines') or []], includes)
    found.folder = folder
    return found


def _eide(root, name, places):
    """Embedded IDE for VS Code (.eide/eide.json), common for 8051, STM8 and Cortex-M projects."""
    try:
        data = json.loads((root / name).read_text(encoding='utf-8', errors='replace'))
    except (OSError, ValueError):
        return None
    folder = str(PurePosixPath(name).parent.parent)
    targets = [t for t in (data.get('targets') or {}).values() if isinstance(t, dict)] if isinstance(data, dict) else []
    settings = max((t.get('cppPreprocessAttrs') or t.get('custom_dep') or {} for t in targets), key=lambda t: len(t.get('defineList') or []), default={})
    compiler = {'SDCC': 'sdcc', 'Keil_C51': 'c51', 'IAR_STM8': 'iar-stm8', 'GNU_SDCC_STM8': 'sdcc', 'COSMIC_STM8': 'cosmic', 'AC5': 'armcc', 'AC6': 'armclang', 'GCC': 'arm-gcc'}
    toolchain = next((str(t.get('toolchain')) for t in targets if t.get('toolchain')), '')
    found = _project(root, name, 'Embedded IDE', compiler.get(toolchain, ''), places, [folder], str(data.get('deviceName') or '') if isinstance(data, dict) else '',
                     settings.get('defineList') or [], settings.get('incList') or [])
    found.folder = folder
    return found


def _reader(name):
    lower = PurePosixPath(name).name.lower()
    if lower.endswith(('.uvprojx', '.uvproj', '.uvmpw')):
        return None if lower.endswith('.uvmpw') else _keil
    if lower.endswith('.ewp'):
        return _iar
    if lower == '.cproject':
        return _eclipse
    if lower == 'configurations.xml' and PurePosixPath(name).parent.name.lower() == 'nbproject':
        return _mplab
    if lower.endswith('.mtpj'):
        return _csplus
    if lower.endswith('.stp'):
        return _stvd
    if lower.endswith(('.cproj', '.cppproj', '.avrgccproj')):
        return _microchip_studio
    if lower.endswith('.emproject'):
        return _segger
    if lower.endswith('.cyprj'):
        return _psoc
    if lower == 'compile_commands.json':
        return _commands
    return None


# When two tools describe the same folder, the one that builds the product wins over editor helpers.
RANK = {'compile_commands.json': 0, 'VS Code': 9, 'Embedded IDE': 5}


def read_projects(root, files):
    """Every IDE project in the folder, the most trustworthy first. `files` are repository paths from walk()."""
    root = Path(root)
    names = [f for f in files if _reader(f)]
    hidden = []
    folders = sorted({str(p) for f in files for p in PurePosixPath(f).parents}, key=lambda d: (d.count('/'), d))[:400]
    for folder in folders:
        for extra in ('.vscode/c_cpp_properties.json', '.eide/eide.json'):
            name = extra if folder == '.' else f'{folder}/{extra}'
            if (root / name).is_file():
                hidden.append(name)
    places = Folder(files)
    found = []
    for name in names[:200] + hidden[:60]:
        reader = _reader(name) or (_vscode if name.endswith('c_cpp_properties.json') else _eide)
        try:
            project = reader(root, name, places)
        except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
            project = None  # an unexpected file is skipped, never fatal
        if project and (project.defines or project.include_dirs or project.chip or project.sources):
            found.append(project)
    return sorted(found, key=lambda p: (RANK.get(p.tool, 3), p.folder.count('/'), p.file))


def settings_for(folder, projects):
    """The IDE projects that describe `folder`: in it, below it or (for 'MDK-ARM/x.uvprojx' next to 'Src') beside its sources."""
    inside = [p for p in projects if folder == '.' or p.folder == folder or p.folder.startswith(folder + '/')]
    return inside or [p for p in projects if any(s.startswith(folder + '/') for s in p.sources)]
