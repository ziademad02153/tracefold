"""Settings read from IDE project files, chip facts, and names worked out when a vendor header is missing."""
import tempfile
import unittest
from pathlib import Path

from execution_core.contracts import ProviderError, Snapshot, identity
from providers import cpp_chips, cpp_repository
from providers.cpp_declarations import Declarations
from providers.cpp_projects import read_projects
from providers.cpp_repository import CHostProvider, inputs_identity, walk

KEIL = """<?xml version="1.0"?><Project><Targets><Target><TargetName>t</TargetName><TargetOption><TargetCommonOption><Device>STM32F103C8</Device></TargetCommonOption>
<TargetArmAds><Cads><PlainCh>1</PlainCh><EnumInt>1</EnumInt><VariousControls><Define>USE_HAL_DRIVER,STM32F103xB, LIMIT=5</Define><IncludePath>..\\inc;..\\Missing</IncludePath></VariousControls></Cads></TargetArmAds></TargetOption>
<Groups><Group><Files><File><FilePath>..\\Src\\main.c</FilePath></File></Files></Group></Groups></Target></Targets></Project>"""
IAR = """<?xml version="1.0"?><project><configuration><name>Debug</name><settings><name>General</name><data><option><name>GenDeviceSelectMenu</name><state>STM8S105K4</state></option></data></settings>
<settings><name>ICCSTM8</name><data><option><name>CCDefines</name><state>BOARD=2</state></option><option><name>CCIncludePaths</name><state>$PROJ_DIR$\\Inc</state></option></data></settings></configuration>
<file><name>$PROJ_DIR$\\Src\\main.c</name></file></project>"""
MPLAB = """<?xml version="1.0"?><configurationDescriptor version="65"><confs><conf name="default" type="2"><toolsSet><targetDevice>PIC16F877A</targetDevice><languageToolchain>XC8</languageToolchain></toolsSet>
<HI-TECH-COMP><property key="define-macros" value="FAST;LEVEL=3"/><property key="extra-include-directories" value="Inc"/></HI-TECH-COMP></conf></confs></configurationDescriptor>"""


class ProjectFileTests(unittest.TestCase):
    def read(self, name, content):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        for path, text in ((name, content), ('Src/main.c', 'int f(void) { return 1; }\n'), ('Inc/main.h', 'int f(void);\n')):
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text, encoding='utf-8')
        return root, read_projects(root, walk(root))

    def test_keil(self):
        root, (project,) = self.read('MDK-ARM/app.uvprojx', KEIL)
        self.assertEqual((project.chip, project.defines, project.include_dirs, project.sources, project.char, project.enums),
                         ('STM32F103C8', ['USE_HAL_DRIVER', 'STM32F103xB', 'LIMIT=5'], ['Inc'], ['Src/main.c'], 'signed', 'int'))
        found = CHostProvider().discover(Snapshot('local/x', 'local', root, 'h', 3), '.')
        config = found['recommended_config']
        self.assertEqual((found['family'], found['chip'], config['plain_char'], config['short_enums']), ('cortex-m', 'STM32F103C8', 'signed', False))
        self.assertIn('LIMIT=5', config['defines'])

    def test_iar_and_mplab_name_the_chip_family(self):
        for name, content, family, define, size in (('app.ewp', IAR, 'stm8', 'BOARD=2', 2), ('nbproject/configurations.xml', MPLAB, 'pic', 'LEVEL=3', 2)):
            root, (project,) = self.read(name, content)
            self.assertEqual(project.include_dirs, ['Inc'])
            found = CHostProvider().discover(Snapshot('local/x', 'local', root, 'h', 3), '.')
            self.assertEqual((found['family'], found['recommended_config']['int_bytes']), (family, size))
            self.assertIn(define, found['recommended_config']['defines'])

    def test_a_broken_or_hostile_project_file_is_skipped(self):
        for content in ('<Project><unclosed', '<!DOCTYPE x [<!ENTITY a "b">]><Project/>', ''):
            self.assertEqual(self.read('app.uvprojx', content)[1], [])


class SettingsTests(unittest.TestCase):
    def test_every_family_has_usable_facts(self):
        for family, chip in cpp_chips.CHIPS.items():
            self.assertIn(chip.char, ('signed', 'unsigned'), family)
            self.assertIn(chip.int_bytes, (2, 4), family)
        self.assertEqual(cpp_chips.family_of_chip('R5F100LE'), 'rl78')

    def test_older_profiles_stay_valid_and_bad_values_are_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'a.c').write_text('int f(void) { return 1; }\n')
            snapshot, provider = Snapshot('local/x', 'local', Path(folder), 'h', 1), CHostProvider()
            old = {'component_root': '.', 'family': 'cortex-m', 'c_std': 'gnu11', 'cxx_std': 'gnu++17', 'include_dirs': [], 'vendor_include_dirs': [], 'defines': [], 'test_timeout': 10, 'memory_check': True}
            self.assertEqual(inputs_identity(provider.validate(snapshot, old)), identity(old))
            for change in ({'plain_char': 'maybe'}, {'int_bytes': 3}, {'dialect': 'a b;'}, {'family': 'z80'}):
                with self.assertRaises(ProviderError):
                    provider.validate(snapshot, {**old, **change})

    def test_a_copy_in_use_is_not_removed(self):
        with tempfile.TemporaryDirectory() as store, tempfile.TemporaryDirectory() as folder:
            before, cpp_repository.ARCHIVES = cpp_repository.ARCHIVES, Path(store)
            try:
                (Path(folder) / 'a.c').write_text('sbit LED = P1^3;\n')
                made = [cpp_repository.source_archive(Snapshot('local/x', 'local', Path(folder), f'h{i}', 1)) for i in range(7)]
                self.assertTrue(all(m.exists() for m in made))
            finally:
                cpp_repository.ARCHIVES = before


class DeclarationTests(unittest.TestCase):
    def test_registers_groups_constants_and_functions(self):
        code = 'void f(void) { GPIOA->ODR |= 1; if (STATUS_REG & 1) TICKS = 70000; Pump_Set(PUMP_CHANNEL_A, 3); }'
        names = Declarations(code, 'cortex-m')
        log = '\n'.join(f"x.c:1:1: error: '{n}' undeclared (first use in this function)" for n in ('GPIOA', 'TICKS', 'PUMP_CHANNEL_A'))
        self.assertTrue(names.absorb(log))
        self.assertTrue(names.calls('Pump_Set|?|int =constant|int =constant\n'))
        text = names.render()
        self.assertIn('extern volatile uint32_t TICKS;', text)
        self.assertIn('#define GPIOA chip_GPIOA', text)
        self.assertIn('int Pump_Set(int, int);', text)
        self.assertIn('PUMP_CHANNEL_A', names.numbers)
        self.assertFalse(names.absorb(log))  # nothing new: the loop ends

    def test_the_projects_own_declaration_wins(self):
        names = Declarations('void f(void) { start(1); }', 'generic')
        names.calls('start|?|int\n')
        self.assertTrue(names.absorb("x.c:9:6: error: conflicting types for 'start'; have 'void(char)'"))
        self.assertNotIn('start', names.render())


if __name__ == '__main__':
    unittest.main()
