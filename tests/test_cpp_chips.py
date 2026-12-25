"""Firmware for 8- and 16-bit appliance chips, written for the vendors' own compilers, built and run on the PC."""
import shutil
import tempfile
import unittest
from pathlib import Path

from execution_core.contracts import Policy, Snapshot
from providers import cpp_dialects as dialects
from providers.cpp_repository import CHostProvider
from tests.test_cpp_provider import image_available


def lines(text, dialect, header=False):
    return dialects.normalize(text, dialect, header, dialects.Symbols(), dialects.constants([text]))


class RewriteTests(unittest.TestCase):
    def test_vendor_words_become_plain_c_on_the_same_line(self):
        cases = [
            ('c51', 'sbit LED = P1^3;\n', '#define LED TF_BIT(P1, 3)\n'),
            ('c51', 'void t0(void) interrupt 1 using 2 {}\n', 'void t0(void) {}\n'),
            ('c51', 'unsigned char code t[] = {1};\nuint8_t data;\n', 'unsigned char  t[] = {1};\nuint8_t data;\n'),
            ('cosmic', '@far @interrupt void tick(void) {}\n', 'void tick(void) {}\n'),
            ('cosmic', 'volatile char PA_ODR @0x5000;\n', 'extern volatile char PA_ODR;\n'),
            ('ccrl', 'P1.3 = 1; x = 1.5;\n', 'TF_BIT(P1, 3) = 1; x = 1.5;\n'),
            ('xc8', 'void __interrupt() isr(void) {}\n', 'void  isr(void) {}\n'),
            ('codewarrior-s08', 'interrupt 7 void isr(void) {}\n', 'void isr(void) {}\n'),
        ]
        for dialect, source, expected in cases:
            self.assertEqual(lines(source, dialect), expected, dialect)

    def test_ordinary_code_and_comments_are_untouched(self):
        source = '/** @brief interrupt handler @{ */\nint data = 1; float f = 1.5f; char *code = "sbit x @0x10";\n__asm volatile ("nop");\n'
        self.assertEqual(lines(source, ''), source)

    def test_include_lines_written_on_windows(self):
        fix = dialects.Includes(['Inc/main.h', 'Src/app.c', 'drv/lcd.h']).fix
        self.assertEqual(fix('Src/app.c', '#include "..\\Inc\\Main.h"\n#include "LCD.H"\n#include <stdio.h>\n'), '#include "../Inc/main.h"\n#include "lcd.h"\n#include <stdio.h>\n')


@unittest.skipUnless(image_available(), 'Docker image for C/C++ is not available')
class ChipBuildTests(unittest.TestCase):
    def check(self, files, family, module, test, expected):
        root = Path(tempfile.mkdtemp(prefix='tf-chip-'))
        try:
            for name, text in files.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding='utf-8')
            snapshot = Snapshot('local/x', 'local', root, 'h-' + root.name, len(files))
            provider = CHostProvider()
            found = provider.discover(snapshot, '.')
            self.assertEqual(found['family'], family)
            config = provider.validate(snapshot, found['recommended_config'])
            environment = provider.prepare(snapshot, config, Policy(prepare_seconds=200))
            state = environment['manifest']['modules'][module]
            self.assertTrue(state['ok'], state['problem'])
            body = f'/* tracefold-module: {module} */\n#include "unity.h"\n#include "tf_fakes.h"\n' + test
            job = provider._job(config, environment, 'run', units=[{'module': module, 'tests': [{'path': 't/test_x.c', 'content': body}]}])
            unit = provider._run(snapshot, job, seconds=200)['units'][0]
            self.assertEqual({t['name']: t['status'] for t in unit['tests']}, expected, str(unit)[:3000] + state['declarations'])
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_stm8_cosmic_thermostat(self):
        self.check({'regs.h': 'volatile char PB_ODR @0x5005;\nvolatile char PB_IDR @0x5006;\n',
                    'main.c': '#include "regs.h"\nstatic int temp;\nvoid control(int t) { temp = t; if (t >= 90) PB_ODR &= ~0x20; else PB_ODR |= 0x20; }\n'
                              '@far @interrupt void tick(void) { _asm("nop"); if (PB_IDR & 1) control(100); }\n'},
                   'stm8', 'main.c', 'void control(int t); void tick(void); extern volatile char PB_ODR, PB_IDR;\n'
                   'void test_heats(void) { control(20); TEST_ASSERT_EQUAL_HEX8(0x20, PB_ODR); TEST_ASSERT_EQUAL_HEX8(0x20, *(volatile unsigned char *)0x5005); }\n'
                   'void test_stops(void) { PB_ODR = 0x20; PB_IDR = 1; tick(); TEST_ASSERT_EQUAL_HEX8(0, PB_ODR); TEST_ASSERT_EQUAL(1, tf_asm_ran("nop")); }\n',
                   {'test_heats': 'passed', 'test_stops': 'passed'})

    def test_8051_without_the_vendor_header(self):
        self.check({'fan.c': '#include <reg52.h>\n#include <intrins.h>\nsbit FAN = P1^3;\nbit running;\nunsigned char code steps[] = {1, 2};\n'
                             'void t0(void) interrupt 1 using 1 { TH0 = 0x3C; if (!P3_2) { FAN = 1; running = 1; } _nop_(); }\n'
                             'unsigned char step(unsigned char data i) { return steps[i]; }\n'},
                   'mcs51', 'fan.c', 'void t0(void); unsigned char step(unsigned char);\n'
                   'void test_key_starts_fan(void) { t0(); TEST_ASSERT_EQUAL_HEX8(0x08, P1); TEST_ASSERT_EQUAL_HEX8(0x3C, TH0); TEST_ASSERT_EQUAL(1, _nop__fake.call_count); }\n'
                   'void test_step(void) { TEST_ASSERT_EQUAL(2, step(1)); }\n', {'test_key_starts_fan': 'passed', 'test_step': 'passed'})

    def test_pic_without_the_vendor_header(self):
        self.check({'kettle.c': '#include <xc.h>\n#define _XTAL_FREQ 4000000\n#pragma config FOSC = HS\n'
                                'void __interrupt() isr(void) { if (INTCONbits.T0IF) { INTCONbits.T0IF = 0; PORTBbits.RB3 = 1; } }\n'
                                'void init(void) { TRISB = 0xF0; GIE = 1; __delay_ms(5); }\n'},
                   'pic', 'kettle.c', 'void isr(void); void init(void);\n'
                   'void test_timer(void) { INTCONbits.T0IF = 1; isr(); TEST_ASSERT_EQUAL_HEX8(0x08, PORTB); TEST_ASSERT_EQUAL(0, INTCONbits.T0IF); }\n'
                   'void test_init(void) { init(); TEST_ASSERT_EQUAL_HEX8(0xF0, TRISB); TEST_ASSERT_EQUAL_HEX8(0x80, INTCON); TEST_ASSERT_EQUAL(5, __delay_ms_fake.arg0_val); }\n',
                   {'test_timer': 'passed', 'test_init': 'passed'})

    def test_rl78_washing_machine_door(self):
        self.check({'iodefine.h': 'typedef struct { unsigned char no0:1; unsigned char no1:1; unsigned char no2:1; unsigned char no3:1; unsigned char r:4; } bitf_t;\n'
                                  '#define P1 (*(volatile __near unsigned char *)0xFF01)\n#define P1_bit (*(volatile __near bitf_t *)0xFF01)\n',
                    'door.c': '#include "iodefine.h"\n#pragma interrupt r_door_isr(vect=INTP0)\nstatic void __near r_door_isr(void) { P1_bit.no3 = 0U; }\n'
                              'void motor_on(void) { P1_bit.no3 = 1U; __EI(); }\n'},
                   'rl78', 'door.c', 'void r_door_isr(void); void motor_on(void);\n'
                   'void test_door_stops_motor(void) { motor_on(); TEST_ASSERT_EQUAL_HEX8(0x08, P1); r_door_isr(); TEST_ASSERT_EQUAL_HEX8(0, P1); TEST_ASSERT_EQUAL(1, __EI_fake.call_count); }\n',
                   {'test_door_stops_motor': 'passed'})

    def test_overflow_that_only_happens_with_two_byte_int(self):
        root = Path(tempfile.mkdtemp(prefix='tf-chip-'))
        try:
            (root / 'timer.c').write_text('#include <stdint.h>\nuint32_t wait_ms(uint8_t seconds) { return seconds * 1000; }\n', encoding='utf-8')
            snapshot = Snapshot('local/x', 'local', root, 'h-' + root.name, 1)
            provider = CHostProvider()
            config = provider.validate(snapshot, {**provider.discover(snapshot, '.')['recommended_config'], 'family': 'stm8', 'word_size': 32, 'int_bytes': 2})
            test = ('/* tracefold-module: timer.c */\n#include "unity.h"\n#include "tf_fakes.h"\n#include <stdint.h>\nuint32_t wait_ms(uint8_t);\n'
                    'void test_short(void) { TEST_ASSERT_EQUAL_UINT32(5000, wait_ms(5)); }\nvoid test_minute(void) { TEST_ASSERT_EQUAL_UINT32(60000ul, wait_ms(60)); }\n')
            job = provider._job(config, {}, 'run', units=[{'module': 'timer.c', 'tests': [{'path': 't/test_t.c', 'content': test}]}])
            unit = provider._run(snapshot, job, seconds=200)['units'][0]
            self.assertEqual({t['status'] for t in unit['tests']}, {'passed'})
            self.assertEqual(unit['chip_numbers']['checked'], 2, unit)
            self.assertEqual([d['test'] for d in unit['chip_numbers']['different']], ['t/test_t.c::test_minute'])
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_safety_review_of_an_appliance_file(self):
        root = Path(tempfile.mkdtemp(prefix='tf-chip-'))
        try:
            (root / 'heat.c').write_text('#include <stdint.h>\n#define SR (*(volatile uint32_t *)0x40004400u)\nint timeout;\nint mode(int s) {\n'
                                         '  while (!(SR & 1u)) { }\n  while (!(SR & 2u) && timeout--) { }\n  switch (s)\n  {\n    case 1:\n      timeout = 5;\n      break;\n    case 2:\n      timeout = 6;\n      break;\n  }\n  return 0;\n}\n', encoding='utf-8')
            snapshot = Snapshot('local/x', 'local', root, 'h-' + root.name, 1)
            provider = CHostProvider()
            config = provider.validate(snapshot, provider.discover(snapshot, '.')['recommended_config'])
            found = provider._run(snapshot, provider._job(config, {}, 'analyze', units=[{'module': 'heat.c'}]), seconds=200)['findings']
            self.assertEqual([f['line'] for f in found if f['id'] == 'waitsForever'], [5], found)
            self.assertIn(('MISRA 16.4', 7), [(f['id'], f['line']) for f in found])
        finally:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
