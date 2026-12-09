"""C/C++ firmware provider: detection, test-file handling, mutation and the in-container harness.

The harness tests build and run real code in the tracefold-cpp image and are skipped when Docker or the image is missing.
"""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from execution_core.contracts import ProviderError, Snapshot
from providers import cpp_generation as gen
from providers import cpp_mutation as mut
from providers import cpp_repository
from providers.cpp_harness import declared_prototypes, drop_name  # noqa: F401  (import check of the harness module)
from providers.cpp_repository import CHostProvider, detect_family, is_test_path, is_vendor

UNITY_FILE = '''/* tracefold-module: src/heater.c */
#include "unity.h"
#include "heater.h"
#include "tf_fakes.h"
void setUp(void) {}
void test_door_open_turns_heater_off(void) {
    heater_update(1);
    TEST_ASSERT_EQUAL(0, heater_percent());
}
void test_no_assert(void) {
    heater_update(0);
}
void test_braces_in_strings(void) {
    const char *s = "}{";
    TEST_ASSERT_EQUAL_STRING("}{", s);
}
'''

GTEST_FILE = '''/* tracefold-module: src/motor.cpp */
#include <gtest/gtest.h>
TEST(Motor, Clamps) { EXPECT_EQ(1, 1); }
TEST(Motor, Skipped) { GTEST_SKIP(); EXPECT_EQ(1, 1); }
'''


def project(files):
    root = Path(tempfile.mkdtemp(prefix='tf-cpp-'))
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding='utf-8')
    return root, Snapshot('local/x', 'local', root, 'h', len(files))


class DetectionTests(unittest.TestCase):
    def test_families(self):
        self.assertEqual(detect_family(['#include "stm32f4xx_hal.h"'], ['a.c']), 'cortex-m')
        self.assertEqual(detect_family(['#include <avr/io.h>'], ['a.c']), 'avr')
        self.assertEqual(detect_family([''], ['sketch.ino']), 'arduino')
        self.assertEqual(detect_family(['#include "esp_log.h"'], ['main.c']), 'esp32')
        self.assertEqual(detect_family(['int x;'], ['a.c']), 'generic')

    def test_include_roots_from_folder_includes(self):
        from providers.cpp_repository import include_dirs
        files = ['lib/src/include/gps/gps.h', 'lib/src/include/gps/opt.h', 'lib/src/gps.c']
        project_dirs, _ = include_dirs(files, ['#include "gps/opt.h"\n'])
        self.assertIn('lib/src/include', project_dirs)
        self.assertIn('lib/src/include/gps', project_dirs)

    def test_missing_config_header_comes_from_project_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'lib').mkdir()
            (root / 'lib' / 'display_conf_template.h').write_text('#define DISPLAY_FONT_7x10\n')
            snap = Snapshot('local/x', 'local', root, 'h', 0)
            body = CHostProvider._from_template(snap, {'component_root': '.'}, 'display_conf.h')
            self.assertIn('#define DISPLAY_FONT_7x10', body)
            self.assertIn('lib/display_conf_template.h', body)
            self.assertIsNone(CHostProvider._from_template(snap, {'component_root': '.'}, 'other.h'))

    def test_splice_keeps_helpers_and_swaps_only_named_tests(self):
        old = 'static int h(void){return 1;}\nvoid test_a(void) { TEST_ASSERT_EQUAL(1, 1); }\nvoid test_b(void) { TEST_ASSERT_EQUAL(2, 2); }\n'
        new = 'static int h(void){return 2;}\nvoid test_a(void) { TEST_ASSERT_EQUAL(9, 9); }\nvoid test_b(void) { TEST_ASSERT_EQUAL(8, 8); }\n'
        result = gen.splice_tests(new, old, {'test_b'})
        self.assertIn('return 2', result)
        self.assertIn('EQUAL(9, 9)', result)
        self.assertIn('EQUAL(2, 2)', result)
        self.assertNotIn('EQUAL(8, 8)', result)

    def test_googletest_names_keep_suite_and_test(self):
        self.assertEqual(gen.scenario_name('Bounce2.Bounce.Update.Rises'), 'Update.Rises')
        self.assertEqual(gen.scenario_name('Ns::Suite.Test'), 'Suite.Test')
        self.assertEqual(gen.scenario_name('test_plain'), 'test_plain')
        # A scenario name written as a sentence becomes a name instead of losing the whole file.
        self.assertEqual(gen.Case(name='Sensor init sets pin', description='d').name, 'Sensor_init_sets_pin')

    def test_built_in_standins_and_chip_guard(self):
        from providers.cpp_standins import STM32_HAL, chip_guard_choice, standin
        self.assertIn('tf_stm32_hal.h', standin('stm32f4xx_hal.h', 'cortex-m'))
        self.assertIn('tf_stm32_hal.h', standin('stm32l4xx_hal_gpio.h', 'cortex-m'))
        self.assertIsNone(standin('stm32f4xx_hal.h', 'avr'))
        self.assertIn('_BEGIN_STD_C', standin('_ansi.h', 'generic'))
        self.assertIn('#define GPIO_PIN_15 ((uint16_t)0x8000U)', STM32_HAL)
        self.assertIn('HAL_StatusTypeDef HAL_I2C_Mem_Write(', STM32_HAL)
        guard = ['#if defined(STM32WB)', '#include "a.h"', '#elif defined(STM32F1)', '#include "b.h"', '#elif defined(STM32F4)',
                 '#include "c.h"', '#else', '#error "pick a family"', '#endif']
        self.assertEqual(chip_guard_choice(guard, 8, []), 'STM32F4')
        self.assertEqual(chip_guard_choice(guard, 8, ['STM32F103xB']), 'STM32F1')
        self.assertIsNone(chip_guard_choice(['int x;', '#error "always"'], 2, []))

    def test_vendor_and_test_paths(self):
        self.assertTrue(is_vendor('Drivers/STM32F4xx_HAL_Driver/Src/stm32f4xx_hal.c'))
        self.assertTrue(is_vendor('Middlewares/Third_Party/FreeRTOS/tasks.c'))
        self.assertFalse(is_vendor('Core/Src/thermostat.c'))
        self.assertTrue(is_test_path('test/test_thermostat.c'))
        self.assertFalse(is_test_path('Core/Src/thermostat.c'))

    def test_discover_and_auto_detection(self):
        root, snapshot = project({
            'Makefile': 'C_DEFS =  \\\n-DUSE_HAL_DRIVER \\\n-DSTM32F407xx\n',
            'Core/Inc/oven.h': '#include "stm32f4xx_hal.h"\nvoid oven_step(void);\n',
            'Core/Src/oven.c': '#include "oven.h"\nvoid oven_step(void) { }\n',
            'Core/Src/system_stm32f4xx.c': 'int SystemCoreClock;\n',
            'Drivers/STM32F4xx_HAL_Driver/Inc/stm32f4xx_hal.h': 'void HAL_Init(void);\n',
        })
        try:
            provider = CHostProvider()
            found = provider.discover(snapshot, '.')
            config = found['recommended_config']
            self.assertEqual(found['family'], 'cortex-m')
            self.assertIn('Make', found['build_systems'])
            self.assertEqual(found['testable_modules'], 1)  # system_*.c and driver sources are not tested
            self.assertIn('STM32F407xx', config['defines'])
            self.assertIn('Core/Inc', config['include_dirs'])
            self.assertIn('Drivers/STM32F4xx_HAL_Driver/Inc', config['vendor_include_dirs'])
            self.assertTrue(CHostProvider.looks_like(snapshot))
            self.assertEqual(list(gen.catalog(snapshot, config)), ['Core/Src/oven.c'])
            with self.assertRaises(ProviderError):
                provider.validate(snapshot, {**config, 'defines': ['X; rm -rf /']})
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_python_project_is_not_firmware(self):
        root, snapshot = project({'app.py': 'x = 1\n', 'lib/util.py': 'y = 2\n'})
        try:
            self.assertFalse(CHostProvider.looks_like(snapshot))
        finally:
            shutil.rmtree(root, ignore_errors=True)


class TestFileTests(unittest.TestCase):
    def test_names_spans_and_removal(self):
        self.assertEqual(gen.test_names(UNITY_FILE), ['test_door_open_turns_heater_off', 'test_no_assert', 'test_braces_in_strings'])
        self.assertEqual(gen.test_names(GTEST_FILE), ['Motor.Clamps', 'Motor.Skipped'])
        trimmed = gen.remove_tests(UNITY_FILE, {'test_no_assert'})
        self.assertEqual(gen.test_names(trimmed), ['test_door_open_turns_heater_off', 'test_braces_in_strings'])
        self.assertIn('"}{"', trimmed)

    def test_unchecked_and_skipped_tests_are_dropped(self):
        self.assertEqual(set(gen.unchecked_tests(UNITY_FILE)), {'test_no_assert'})
        self.assertEqual(set(gen.unchecked_tests(GTEST_FILE)), {'Motor.Skipped'})
        record = {'preview': {'test_no_assert': {}}}
        code = gen.finalize('t.c', UNITY_FILE, record)
        self.assertNotIn('test_no_assert', code)
        self.assertEqual(record['dropped'][0]['test'], 'test_no_assert')

    def test_compiler_errors_point_at_tests(self):
        log = 'tracefold_tests/t.c:12:5: error: unknown type name'
        self.assertEqual(gen.tests_at_lines(UNITY_FILE, gen._compiler_lines(log, 'tracefold_tests/t.c')), {'test_no_assert'})
        # A test calling a function that is static in the module fails at link time; only that test is blamed.
        link = '/usr/bin/ld: tracefold_tests/t.c:12: undefined reference to `set_heater\'\ncollect2: error: ld returned 1 exit status'
        self.assertEqual(gen._compiler_lines(link, 'tracefold_tests/t.c'), {12})

    def test_validation_requires_module_marker_and_assertions(self):
        root, snapshot = project({'src/heater.c': 'void heater_update(int d) {}\n'})
        config = {'component_root': '.'}
        try:
            good = gen.remove_tests(UNITY_FILE, {'test_no_assert'})
            checked = gen.validate_proposal(snapshot, config, {'files': [{'path': 'tracefold_tests/t.c', 'content': good}], 'metadata': {}}, 'k')
            self.assertEqual([s['name'] for s in checked['metadata']['scenarios']], ['test_door_open_turns_heater_off', 'test_braces_in_strings'])
            for bad in (good.replace('tracefold-module: src/heater.c', 'tracefold-module: src/missing.c'), UNITY_FILE,
                        good + '\nint main(void) { return 0; }\n', good.replace('TEST_ASSERT_EQUAL(0', 'system("x"); TEST_ASSERT_EQUAL(0')):
                with self.assertRaises(ProviderError):
                    gen.validate_proposal(snapshot, config, {'files': [{'path': 'tracefold_tests/t.c', 'content': bad}], 'metadata': {}}, 'k')
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_prompt_facts(self):
        source = '/* The heater must be off when the door is open. */\nif (t >= MAX_TEMP) off();\nif (level < 20) on();\n'
        self.assertEqual({b['limit'] for b in gen.boundaries(source)}, {'MAX_TEMP', '20'})
        self.assertTrue(any('door is open' in rule for rule in gen.documented_rules(source)))

    def test_boundary_edge_values(self):
        header = '#define MAX_PAYLOAD 16\n#define LIMIT (0x20u)\n'
        source = 'if (n == 0 || n > MAX_PAYLOAD + 1) return -1;\nif (t < target - 2) on();\nif (v >= LIMIT) off();\n'
        found = {b['limit']: b.get('edge_values') for b in gen.boundaries(source, context=header)}
        self.assertEqual(found['MAX_PAYLOAD + 1'], [16, 17, 18])
        self.assertEqual(found['LIMIT'], [31, 32, 33])
        self.assertEqual(found['target - 2'], ['target - 3', 'target - 2', 'target - 1'])
        self.assertIsNone(found['0'])

    def test_brace_lists_are_moved_out_of_unity_macros(self):
        code = ('void test_a(void) {\n'
                '    TEST_ASSERT_EQUAL_UINT8_ARRAY({1, 2, 3}, out, 3);\n'
                '    TEST_ASSERT_EQUAL_MEMORY((uint16_t[]){0x10, 0x20}, words, 4);\n'
                '    TEST_ASSERT_EQUAL_STRING("{a, b}", text);\n'
                '}\n')
        fixed = gen.hoist_brace_lists(code)
        self.assertIn('    const uint8_t tf_list_1[] = {1, 2, 3};\n    TEST_ASSERT_EQUAL_UINT8_ARRAY(tf_list_1, out, 3);', fixed)
        self.assertIn('    const uint16_t tf_list_2[] = {0x10, 0x20};\n    TEST_ASSERT_EQUAL_MEMORY(tf_list_2, words, 4);', fixed)
        self.assertIn('TEST_ASSERT_EQUAL_STRING("{a, b}", text);', fixed)
        self.assertEqual(gen.hoist_brace_lists(fixed), fixed)

    def test_code_bug_needs_a_documented_rule(self):
        documented = 'Frames: 0xAA, length N (1..16), N payload bytes. At or above (target + 2 C) the heater turns off.'
        self.assertTrue(gen.grounded('The header says "length N (1..16), N payload bytes"', documented))
        self.assertTrue(gen.grounded('At or above (target + 2 C) the heater turns off.', documented))
        self.assertFalse(gen.grounded('The function must return FALSE when given a NULL data pointer', documented))
        self.assertFalse(gen.grounded('', documented))
        verdicts = gen.ground_verdicts([{'test': 'a', 'verdict': 'code_bug', 'confidence': 'high', 'requirement': 'NULL input must be rejected',
                                         'explanation': 'x'},
                                        {'test': 'b', 'verdict': 'code_bug', 'confidence': 'high', 'requirement': 'length N (1..16), N payload bytes',
                                         'explanation': 'y'}], documented)
        self.assertEqual([(v['verdict'], v['confidence']) for v in verdicts], [('unclear', 'low'), ('code_bug', 'high')])

    def test_long_traces_keep_their_end(self):
        from providers.cpp_harness import compress_trace
        steps = [{'file': 'p.c', 'line': 10 + (i % 3), 'function': 'parse', 'values': []} for i in range(1000)]
        text = ['header'] + [f'p.c:{s["line"]} parse: step {i}' for i, s in enumerate(steps)]
        result = compress_trace(text, steps, cut=False)
        self.assertIn('step 999', result)
        self.assertIn('step 0', result)
        self.assertIn('steps skipped', result)
        self.assertNotIn('step 500\n', result)

    def test_only_sure_wrong_expectations_are_corrected(self):
        verdicts = [{'test': 'a', 'verdict': 'wrong_expectation', 'confidence': 'high', 'requirement': 'length is 1..16'},
                    {'test': 'b', 'verdict': 'wrong_expectation', 'confidence': 'high', 'requirement': 'none found'},
                    {'test': 'c', 'verdict': 'wrong_expectation', 'confidence': 'medium', 'requirement': 'length is 1..16'},
                    {'test': 'd', 'verdict': 'code_bug', 'confidence': 'high', 'requirement': 'length is 1..16'}]
        picked = gen._wrong(verdicts)
        self.assertEqual([v['test'] for v in picked], ['a', 'b'])
        # Without a documented rule the mistake is in the test's setup, and only the setup is corrected.
        self.assertEqual(picked[0]['requirement'], 'length is 1..16')
        self.assertEqual(picked[1]['requirement'], gen.SETUP_RULE)


class MutationTests(unittest.TestCase):
    SOURCE = ('int f(int t, unsigned r) {\n'
              '    /* a < b in a comment */ const char *s = "x == y";\n'
              '    if (t >= 100 && r != 0) { GPIOA->ODR |= (1u << 5); return 1; }\n'
              '    gpio_write(5, 0);\n'
              '    return t - 1;\n'
              '}\n')

    def test_operators_and_calls_but_not_comments_or_strings(self):
        found = mut.mutants(self.SOURCE, set(range(1, 7)), 200)
        whats = {m['what'] for m in found}
        self.assertIn('`>=` changed to `>` (boundary)', whats)
        self.assertIn('`&&` changed to `||`', whats)
        self.assertIn('bit set `|=` changed to `&=`', whats)
        self.assertIn('the call `gpio_write(…)` removed', whats)
        self.assertIn('`-` changed to `+`', whats)
        self.assertFalse([m for m in found if m['line'] == 2])
        for m in found:
            changed = mut.apply(self.SOURCE, m)
            self.assertNotEqual(changed, self.SOURCE)

    def test_only_executed_lines(self):
        self.assertTrue(all(m['line'] == 4 for m in mut.mutants(self.SOURCE, {4})))


class HarnessPrototypeTests(unittest.TestCase):
    def test_parameter_names_are_removed_for_fakes(self):
        self.assertEqual(drop_name('const uint8_t *data'), 'const uint8_t *')
        self.assertEqual(drop_name('uint16_t channel'), 'uint16_t')
        self.assertEqual(drop_name('unsigned int'), 'unsigned int')
        self.assertEqual(drop_name('uint8_t buf[16]'), 'uint8_t *')
        self.assertEqual(drop_name('struct device *dev'), 'struct device *')


def image_available():
    try:
        return subprocess.run(['docker', 'image', 'inspect', 'tracefold-cpp:1'], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@unittest.skipUnless(image_available(), 'Docker image tracefold-cpp:1 is not available')
class HarnessRunTests(unittest.TestCase):
    """Builds a register-level module with automatic fakes and runs Unity tests with memory checking."""

    def test_fakes_registers_memory_errors_and_hangs(self):
        root, snapshot = project({
            'inc/board.h': '#include <stdint.h>\n#define ODR (*(volatile uint32_t *)0x40020014u)\n#define SR (*(volatile uint32_t *)0x40004400u)\n'
                           'void led(int on);\nuint32_t now_ms(void);\n',
            'src/ctl.c': '#include "board.h"\nint ctl_avg(const int *s, int n) { int t = 0; for (int i = 0; i <= n; i++) t += s[i]; return t / n; }\n'
                         'void ctl_on(void) { ODR |= 1u << 5; led(1); }\nvoid ctl_wait(void) { while (!(SR & 1u)) { } }\n',
        })
        test = ('/* tracefold-module: src/ctl.c */\n#include "unity.h"\n#include "board.h"\n#include "tf_fakes.h"\n'
                'int ctl_avg(const int *s, int n); void ctl_on(void); void ctl_wait(void);\n'
                'void test_on(void) { ctl_on(); TEST_ASSERT_BITS_HIGH(1u << 5, ODR); TEST_ASSERT_EQUAL(1, led_fake.arg0_val); }\n'
                'void test_avg(void) { int s[2] = {2, 4}; TEST_ASSERT_EQUAL(3, ctl_avg(s, 2)); }\n'
                'void test_wait_ready(void) { SR = 1; ctl_wait(); TEST_ASSERT_TRUE(1); }\n'
                'void test_wait_forever(void) { ctl_wait(); TEST_ASSERT_TRUE(1); }\n')
        config = {'component_root': '.', 'family': 'generic', 'c_std': 'gnu11', 'cxx_std': 'gnu++17', 'include_dirs': ['inc'],
                  'vendor_include_dirs': [], 'defines': [], 'test_timeout': 3, 'memory_check': True}
        try:
            provider = CHostProvider()
            job = provider._job(config, {}, 'run', units=[{'module': 'src/ctl.c', 'tests': [{'path': 't/test_ctl.c', 'content': test}]}])
            unit = provider._run(snapshot, job, seconds=300)['units'][0]
            status = {t['name']: t for t in unit['tests']}
            self.assertEqual(status['test_on']['status'], 'passed')
            self.assertEqual(status['test_wait_ready']['status'], 'passed')
            self.assertEqual(status['test_avg']['status'], 'failed')
            self.assertIn('past the end of a local array', status['test_avg']['detail'])
            self.assertEqual(status['test_wait_forever']['status'], 'failed')
            self.assertIn('did not finish', status['test_wait_forever']['detail'])
            self.assertEqual([f['name'] for f in unit['build']['fakes']['functions']], ['led'])
            self.assertGreater(unit['coverage']['percent'], 50)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_cxx_classes_from_other_files_get_recording_fakes(self):
        root, snapshot = project({
            'inc/Pin.h': '#pragma once\nclass Pin {\npublic:\n    enum Mode { IN, OUT };\n    Pin(int n, Mode m);\n    void write(bool v) const;\n'
                         '    int read();\n    static long now();\n};\nclass Led { public: virtual void on() = 0; virtual void set(bool s); '
                         'virtual ~Led() = default; };\nnamespace hw { int scale(int v); void logf(const char *f, ...); }\n',
            'src/Relay.cpp': '#include "Pin.h"\nclass Relay { public: explicit Relay(Pin& p) : p_(p) {} void on() const; int level(); Pin& p_; };\n'
                             'void Relay::on() const { p_.write(true); }\nint Relay::level() { hw::logf("level %d", 3); return p_.read() * 2 + hw::scale(3) + (int)Pin::now(); }\n'
                             'struct Green : Led { void on() override { set(true); } };\nvoid green_on() { Green g; g.on(); }\n',
        })
        test = ('/* tracefold-module: src/Relay.cpp */\n#include "unity.h"\n#include "Pin.h"\n#include "tf_fakes.h"\n'
                'class Relay { public: explicit Relay(Pin& p) : p_(p) {} void on() const; int level(); Pin& p_; };\nvoid green_on();\n'
                'void setUp(void) { tf_reset_fakes(); }\nvoid tearDown(void) {}\n'
                'void test_on_writes_high(void) { Pin pin(4, Pin::OUT); Relay r(pin); r.on();\n'
                '  TEST_ASSERT_EQUAL(1, tf::calls("Pin::write")); TEST_ASSERT_TRUE(tf::arg<bool>("Pin::write", 0));\n'
                '  TEST_ASSERT_EQUAL(4, tf::arg<int>("Pin::Pin", 0)); }\n'
                'void test_level_uses_results(void) { Pin pin(1, Pin::IN); Relay r(pin); tf::returns("Pin::read", 21); tf::returns("hw::scale", 1);\n'
                '  tf::returns("Pin::now", 5L); TEST_ASSERT_EQUAL(48, r.level());\n'
                '  TEST_ASSERT_EQUAL(1, tf::calls("hw::logf")); TEST_ASSERT_EQUAL_STRING("level %d", tf::arg<const char *>("hw::logf", 0)); }\n'
                'void test_reset_between_tests(void) { TEST_ASSERT_EQUAL(0, tf::calls("Pin::write")); green_on(); TEST_ASSERT_EQUAL(1, tf::calls("Led::set")); }\n')
        config = {'component_root': '.', 'family': 'generic', 'c_std': 'gnu11', 'cxx_std': 'gnu++17', 'include_dirs': ['inc'],
                  'vendor_include_dirs': [], 'defines': [], 'test_timeout': 3, 'memory_check': True}
        try:
            provider = CHostProvider()
            job = provider._job(config, {}, 'run', units=[{'module': 'src/Relay.cpp', 'tests': [{'path': 't/test_relay.cpp', 'content': test}]}])
            unit = provider._run(snapshot, job, seconds=300)['units'][0]
            self.assertEqual({t['name']: t['status'] for t in unit['tests']},
                             {'test_on_writes_high': 'passed', 'test_level_uses_results': 'passed', 'test_reset_between_tests': 'passed'},
                             str({k: v for k, v in unit.items() if k != 'build'})[:3000])
            self.assertIn('Pin::write(bool) const', unit['build']['fakes']['methods'])
            self.assertEqual(unit['build']['fakes']['unresolved'], [])
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_arduino_sketch_with_files_and_cxx_globals(self):
        # Like an ESP32 appliance: a header uses String without including Arduino.h, settings are saved to flash files,
        # a C++ global and a const version string live in other files.
        root, snapshot = project({
            'src/Settings.h': '#pragma once\nextern bool busy;\nstruct Settings { String name; int save(const __FlashStringHelper *tag); };\n',
            'src/Settings.cpp': '#include "Settings.h"\n#include <LittleFS.h>\nextern const char version[8];\n'
                                'int Settings::save(const __FlashStringHelper *tag) {\n  if (busy || !LittleFS.begin()) return -1;\n'
                                '  File f = LittleFS.open("/cfg.txt", "w");\n  f.print(tag); f.write((uint8_t)\':\'); f.print(name); f.print(version);\n'
                                '  f.close();\n  return (int)LittleFS.open("/cfg.txt").size();\n}\n',
            '.git/HEAD': 'ref: refs/heads/main\n',
        })
        test = ('/* tracefold-module: src/Settings.cpp */\n#include "unity.h"\n#include "Settings.h"\n#include "tf_fakes.h"\n'
                'void setUp(void) { tf_reset_fakes(); LittleFS.files.clear(); busy = false; }\nvoid tearDown(void) {}\n'
                'void test_saved_to_flash(void) { Settings s; s.name = "espresso"; TEST_ASSERT_EQUAL(10, s.save(F("n")));\n'
                '  TEST_ASSERT_EQUAL_STRING("n:espresso", LittleFS.files["/cfg.txt"].c_str()); }\n'
                'void test_busy_refuses(void) { busy = true; Settings s; TEST_ASSERT_EQUAL(-1, s.save(F("n"))); TEST_ASSERT_FALSE(LittleFS.exists("/cfg.txt")); }\n')
        config = {'component_root': '.', 'family': 'arduino', 'c_std': 'gnu11', 'cxx_std': 'gnu++17', 'include_dirs': ['src'],
                  'vendor_include_dirs': [], 'defines': [], 'test_timeout': 3, 'memory_check': True}
        try:
            archive = cpp_repository.source_archive(snapshot)
            import tarfile
            with tarfile.open(archive) as tar:
                names = tar.getnames()
            self.assertIn('src/Settings.cpp', names)
            self.assertFalse([n for n in names if n.startswith('.git')])
            provider = CHostProvider()
            job = provider._job(config, {}, 'run', units=[{'module': 'src/Settings.cpp', 'tests': [{'path': 't/test_settings.cpp', 'content': test}]}])
            unit = provider._run(snapshot, job, seconds=300)['units'][0]
            self.assertEqual({t['name']: t['status'] for t in unit['tests']}, {'test_saved_to_flash': 'passed', 'test_busy_refuses': 'passed'},
                             str({k: v for k, v in unit.items() if k != 'build'})[:3000])
            self.assertEqual({v['name'] for v in unit['build']['fakes']['variables']}, {'busy', 'version'})
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_data_tables_from_other_files_are_linked_for_real(self):
        root, snapshot = project({
            'inc/font.h': '#pragma once\n#include <stdint.h>\ntypedef struct { uint8_t w; const uint8_t *bits; } font_t;\nextern const font_t Font_5;\n'
                          'extern const uint8_t gain_table[4];\nint glyph_width(void);\nint gain(int i);\nint other(void);\n',
            'src/font_data.c': '#include "font.h"\nstatic const uint8_t b[2] = {1, 2};\nconst font_t Font_5 = {5, b};\n'
                               'const uint8_t gain_table[4] = {10, 20, 30, 40};\n',
            'src/glyph.c': '#include "font.h"\nint glyph_width(void) { return Font_5.w + Font_5.bits[1]; }\n'
                           'int gain(int i) { return gain_table[i] + other(); }\n',
        })
        test = ('/* tracefold-module: src/glyph.c */\n#include "unity.h"\n#include "font.h"\n#include "tf_fakes.h"\n'
                'void test_width(void) { TEST_ASSERT_EQUAL(7, glyph_width()); }\n'
                'void test_gain(void) { other_fake.return_val = 1; TEST_ASSERT_EQUAL(31, gain(2)); }\n')
        config = {'component_root': '.', 'family': 'generic', 'c_std': 'gnu11', 'cxx_std': 'gnu++17', 'include_dirs': ['inc'],
                  'vendor_include_dirs': [], 'defines': [], 'test_timeout': 3, 'memory_check': True}
        try:
            provider = CHostProvider()
            job = provider._job(config, {}, 'run', units=[{'module': 'src/glyph.c', 'tests': [{'path': 't/test_glyph.c', 'content': test}]}])
            unit = provider._run(snapshot, job, seconds=300)['units'][0]
            self.assertEqual({t['name']: t['status'] for t in unit['tests']}, {'test_width': 'passed', 'test_gain': 'passed'}, str({k: v for k, v in unit.items() if k != 'build'})[:3000])
            linked = {v['name']: v.get('linked_from') for v in unit['build']['fakes']['variables']}
            self.assertEqual(linked, {'Font_5': 'src/font_data.c', 'gain_table': 'src/font_data.c'})
        finally:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
