"""Builds and runs C/C++ firmware tests on the host, inside the tracefold-cpp container.

Runs with the project mounted read-only at /source and this job at /control/job.json.
Standard library only. One module is compiled for real; everything it calls outside
itself is replaced by an automatic fake (link seam), so tests can control and inspect
hardware calls without a device. Memory-mapped registers are backed by ordinary RAM.

Each test runs in its own process, so a crash or endless loop affects only that test
and module-level state starts fresh every time.
"""
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

try:
    from cpp_declarations import Declarations  # beside this file inside the container
except ImportError:
    from .cpp_declarations import Declarations

UNITY = Path('/opt/tracefold/unity')
FFF = Path('/opt/tracefold/fff')
WORK = Path('/tmp/tf')
SHIM = WORK / 'shim'
PLUGIN = Path('/opt/tracefold/tf_chip_plugin.so')
CHIP16 = Path('/opt/tracefold/chip16/bin')  # compiler and simulator of a processor whose int has 2 bytes
C_EXT = ('.c',)
CXX_EXT = ('.cpp', '.cc', '.cxx', '.ino')
TEST_FN = re.compile(r'^\s*void\s+(test\w*)\s*\(\s*(?:void)?\s*\)\s*\{', re.M)
GTEST = re.compile(r'^\s*(?:TEST|TEST_F|TEST_P)\s*\(\s*(\w+)\s*,\s*(\w+)\s*\)', re.M)
UNDEFINED = re.compile(r"undefined reference to [`']([^'`]+)'")
MULTIPLE = re.compile(r"multiple definition of [`']([^'`]+)'")
MISSING_HEADER = re.compile(r'fatal error: ([^:\n]+): No such file or directory')
UNITY_LINE = re.compile(r'^(.*?):(\d+):(\w+):(PASS|FAIL|IGNORE)(?::\s?(.*))?$', re.M)
SANITIZER = re.compile(r'(==\d+==ERROR: AddressSanitizer: .*|runtime error: .*)')
ANSI = re.compile(r'\x1b\[[0-9;]*m')
LIBRARY_PREFIXES = ('Unity', 'UNITY_', 'unity', 'setUp', 'tearDown', 'main', '__gcov', '__asan', '__ubsan', '_GLOBAL', 'fff', 'tf_')


def sh(args, cwd=None, timeout=120, env=None):
    """Run a command; output goes to a file so helper processes left behind cannot hold it open."""
    started = time.monotonic()
    with tempfile.TemporaryFile() as sink:
        proc = subprocess.Popen(args, cwd=cwd, stdout=sink, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env, start_new_session=True)
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            code = None
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        if code is None:
            proc.wait()
        sink.seek(0)
        out = ANSI.sub('', sink.read().decode(errors='replace'))
    return code, out, time.monotonic() - started


# ---------------------------------------------------------------- host shims

HOST_H = r'''
/* Tracefold host build: included before every file. */
#ifndef TRACEFOLD_HOST_H
#define TRACEFOLD_HOST_H
#define TRACEFOLD_HOST 1
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
/* Data memory below 0x10000, where 8- and 16-bit chips keep their registers: address N is tf_low_memory[N]. */
extern unsigned char tf_low_memory[0x10000];
#define tf_avr_io tf_low_memory
/* Special function registers of 8051 chips (0x80 to 0xFF), a space of their own. */
extern unsigned char tf_sfr[0x100];
void tf_reset_registers(void);
/* Inline assembly is not executed: each piece is recorded here instead (last text, how many so far). */
extern const char *tf_last_asm;
extern unsigned long tf_asm_count;
void tf_asm(const char *text);
int tf_asm_value(const char *text, ...);
int tf_asm_ran(const char *text);   /* how many times assembly starting with this text ran */
#ifdef __cplusplus
}
#endif
/* One bit of a byte-wide register, usable on both sides of an assignment. */
typedef struct { unsigned char b0:1, b1:1, b2:1, b3:1, b4:1, b5:1, b6:1, b7:1; } tf_bits_t;
typedef struct { unsigned short b0:1, b1:1, b2:1, b3:1, b4:1, b5:1, b6:1, b7:1, b8:1, b9:1, b10:1, b11:1, b12:1, b13:1, b14:1, b15:1; } tf_bits16_t;
#define TF_BIT_(byte, n) (((volatile tf_bits_t *)&(byte))->b##n)
#define TF_BIT(byte, n) TF_BIT_(byte, n)
#define TF_BIT16_(word, n) (((volatile tf_bits16_t *)&(word))->b##n)
#define TF_BIT16(word, n) TF_BIT16_(word, n)
#endif
'''

HOST_C = r'''
#define _GNU_SOURCE
#include <stdarg.h>
#include <stdint.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
__attribute__((aligned(16))) unsigned char tf_low_memory[0x10000];
__attribute__((aligned(16))) unsigned char tf_sfr[0x100];
@PLACED@
/* A number turned into a pointer (see tf_chip_plugin.cc): addresses below 0x10000 live in tf_low_memory. */
void *tf_low_pointer(unsigned long address) { return address - 1 < 0xFFFF ? (void *)(tf_low_memory + address) : (void *)address; }
unsigned long tf_low_number(const volatile void *pointer) {
    uintptr_t number = (uintptr_t)pointer, base = (uintptr_t)tf_low_memory;
    return number - base < 0x10000 ? number - base : number;
}
/* Address windows of microcontrollers that a PC program can map. Mapping them as ordinary memory lets register code run;
   tests read and write the same registers. Flash reads as erased (0xFF) until a test writes to it. */
static const struct { uintptr_t start, size; int flash; } tf_windows[] = {
    {0x3FF00000u, 0x20200000u, 0},  /* ESP32 DPORT .. STM32/nRF/SAM peripherals .. ESP32-S3/C3 0x6000_0000 */
    {0xA0000000u, 0x00100000u, 0},  /* STM32 FMC/QSPI control */
    {0xE0000000u, 0x00100000u, 0},  /* Cortex-M system control: NVIC, SysTick, SCB */
    {0x00010000u, 0x003F0000u, 0},  /* 20/24-bit data addresses: RL78 0xF0000, RX 0x80000, MSP430X, STM8 flash */
#if @FLASH@
    {0x08000000u, 0x00200000u, 1},  /* STM32/GD32 flash: settings kept in the last pages are read through pointers */
    {0x1FFF0000u, 0x00010000u, 1},  /* STM32 system memory: unique id, factory calibration values */
#endif
};
#define TF_WINDOWS (sizeof tf_windows / sizeof tf_windows[0])
static unsigned char tf_mapped[TF_WINDOWS];
const char *tf_last_asm = "";
unsigned long tf_asm_count;
static struct { const char *text; int times; } tf_asm_log[64];
void tf_asm(const char *text) {
    tf_last_asm = text;
    tf_asm_count++;
    for (unsigned i = 0; i < sizeof tf_asm_log / sizeof tf_asm_log[0]; i++) {
        if (!tf_asm_log[i].text) tf_asm_log[i].text = text;
        if (tf_asm_log[i].text == text || strcmp(tf_asm_log[i].text, text) == 0) { tf_asm_log[i].times++; return; }
    }
}
int tf_asm_value(const char *text, ...) { tf_asm(text); return 0; }
int tf_asm_ran(const char *text) {
    int times = 0;
    for (unsigned i = 0; i < sizeof tf_asm_log / sizeof tf_asm_log[0] && tf_asm_log[i].text; i++) {
        const char *at = tf_asm_log[i].text;
        while (*at == ' ' || *at == '\t' || *at == '\n') at++;
        if (strncasecmp(at, text, strlen(text)) == 0) times += tf_asm_log[i].times;
    }
    return times;
}
void tf_reset_registers(void) {
    /* Registers read as zero at the start of every test; untouched pages cost nothing. */
    for (unsigned i = 0; i < TF_WINDOWS; i++)
        if (tf_mapped[i]) {
            if (tf_windows[i].flash) memset((void *)tf_windows[i].start, 0xFF, tf_windows[i].size);
            else madvise((void *)tf_windows[i].start, tf_windows[i].size, MADV_DONTNEED);
        }
    memset(tf_low_memory, 0, sizeof tf_low_memory);
    memset(tf_sfr, 0, sizeof tf_sfr);
    memset(tf_asm_log, 0, sizeof tf_asm_log);
    tf_last_asm = "";
    tf_asm_count = 0;
}
extern void __gcov_dump(void) __attribute__((weak));
extern void __sanitizer_set_death_callback(void (*callback)(void)) __attribute__((weak));
static void tf_save_coverage(void) { if (__gcov_dump) __gcov_dump(); }
__attribute__((constructor)) static void tf_map_registers(void) {
    /* Lines a test ran before a memory error still count as covered. */
    if (__sanitizer_set_death_callback) __sanitizer_set_death_callback(tf_save_coverage);
    /* Never replaces an existing mapping: if an address range is taken, that window is simply not provided. */
    for (unsigned i = 0; i < TF_WINDOWS; i++) {
        void *at = mmap((void *)tf_windows[i].start, tf_windows[i].size, PROT_READ | PROT_WRITE,
                        MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE | MAP_NORESERVE, -1, 0);
        tf_mapped[i] = at == (void *)tf_windows[i].start;
        if (at != MAP_FAILED && !tf_mapped[i]) munmap(at, tf_windows[i].size);
        if (tf_mapped[i] && tf_windows[i].flash) memset(at, 0xFF, tf_windows[i].size);
    }
}
'''


def host_support(job):
    """The C file with the registers' memory. Names the project puts at a fixed address (`char PA_ODR @0x5000;`) become
    aliases of that address, so the name and the address are the same memory."""
    lines = []
    for name, (space, address) in sorted((job.get('placed') or {}).items()):
        if not re.fullmatch(r'[A-Za-z_]\w*', name):
            continue
        base = 'tf_sfr' if space == 'sfr' else 'tf_low_memory'
        if space == 'sfr' and address > 0xFF or address >= 0x10000:
            lines.append(f'__asm__(".globl {name}\\n.set {name}, {address}");')
        else:
            lines.append(f'__asm__(".globl {name}\\n.set {name}, {base} + {address}");')
    flash = '1' if job.get('family') in ('cortex-m', 'arduino', 'riscv') else '0'
    return HOST_C.replace('@PLACED@', '\n'.join(lines)).replace('@FLASH@', flash)

CMSIS_COMPILER = r'''
/* Host replacement for the CMSIS compiler layer: intrinsics become plain C, interrupt state is observable. */
#ifndef TF_CMSIS_COMPILER_H
#define TF_CMSIS_COMPILER_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef struct { uint32_t primask, faultmask, basepri, control, msp, psp, wfi_count, nop_count; } tf_cpu_t;
extern tf_cpu_t tf_cpu;
#ifdef __cplusplus
}
#endif
#ifndef __ASM
#define __ASM __asm
#endif
#ifndef __INLINE
#define __INLINE inline
#endif
#ifndef __STATIC_INLINE
#define __STATIC_INLINE static inline
#endif
#ifndef __STATIC_FORCEINLINE
#define __STATIC_FORCEINLINE static inline
#endif
#ifndef __NO_RETURN
#define __NO_RETURN __attribute__((__noreturn__))
#endif
#ifndef __USED
#define __USED __attribute__((used))
#endif
#ifndef __WEAK
#define __WEAK __attribute__((weak))
#endif
#ifndef __PACKED
#define __PACKED __attribute__((packed, aligned(1)))
#endif
#ifndef __PACKED_STRUCT
#define __PACKED_STRUCT struct __attribute__((packed, aligned(1)))
#endif
#ifndef __PACKED_UNION
#define __PACKED_UNION union __attribute__((packed, aligned(1)))
#endif
#ifndef __ALIGNED
#define __ALIGNED(x) __attribute__((aligned(x)))
#endif
#ifndef __RESTRICT
#define __RESTRICT __restrict
#endif
#ifndef __COMPILER_BARRIER
#define __COMPILER_BARRIER() __asm__ volatile("" ::: "memory")
#endif
#ifndef __UNALIGNED_UINT32
#define __UNALIGNED_UINT32(x) (*(uint32_t *)(x))
#endif
#define __UNALIGNED_UINT16_READ(addr) (*(const uint16_t *)(addr))
#define __UNALIGNED_UINT16_WRITE(addr, val) ((*(uint16_t *)(addr)) = (val))
#define __UNALIGNED_UINT32_READ(addr) (*(const uint32_t *)(addr))
#define __UNALIGNED_UINT32_WRITE(addr, val) ((*(uint32_t *)(addr)) = (val))
#define __PROGRAM_START main
#define __INITIAL_SP tf_initial_sp
#define __STACK_LIMIT tf_stack_limit
#define __VECTOR_TABLE tf_vector_table
#define __VECTOR_TABLE_ATTRIBUTE
static inline void __NOP(void) { tf_cpu.nop_count++; }
static inline void __WFI(void) { tf_cpu.wfi_count++; }
static inline void __WFE(void) { tf_cpu.wfi_count++; }
static inline void __SEV(void) {}
static inline void __ISB(void) {}
static inline void __DSB(void) {}
static inline void __DMB(void) {}
#define __BKPT(value) ((void)(value))
static inline uint32_t __REV(uint32_t v) { return __builtin_bswap32(v); }
static inline uint32_t __REV16(uint32_t v) { return ((v & 0xFF00FF00u) >> 8) | ((v & 0x00FF00FFu) << 8); }
static inline int16_t __REVSH(int16_t v) { return (int16_t)__builtin_bswap16((uint16_t)v); }
static inline uint32_t __ROR(uint32_t v, uint32_t n) { n %= 32u; return n ? (v >> n) | (v << (32u - n)) : v; }
static inline uint32_t __RBIT(uint32_t v) { uint32_t r = 0; for (int i = 0; i < 32; i++) { r = (r << 1) | (v & 1u); v >>= 1; } return r; }
static inline uint8_t __CLZ(uint32_t v) { return v ? (uint8_t)__builtin_clz(v) : 32u; }
static inline int32_t __SSAT(int32_t v, uint32_t sat) { int32_t max = (int32_t)((1u << (sat - 1u)) - 1u), min = -max - 1; return v > max ? max : v < min ? min : v; }
static inline uint32_t __USAT(int32_t v, uint32_t sat) { uint32_t max = (1u << sat) - 1u; return v < 0 ? 0u : (uint32_t)v > max ? max : (uint32_t)v; }
static inline uint32_t __LDREXW(volatile uint32_t *a) { return *a; }
static inline uint16_t __LDREXH(volatile uint16_t *a) { return *a; }
static inline uint8_t __LDREXB(volatile uint8_t *a) { return *a; }
static inline uint32_t __STREXW(uint32_t v, volatile uint32_t *a) { *a = v; return 0u; }
static inline uint32_t __STREXH(uint16_t v, volatile uint16_t *a) { *a = v; return 0u; }
static inline uint32_t __STREXB(uint8_t v, volatile uint8_t *a) { *a = v; return 0u; }
static inline void __CLREX(void) {}
static inline void __enable_irq(void) { tf_cpu.primask = 0u; }
static inline void __disable_irq(void) { tf_cpu.primask = 1u; }
static inline void __enable_fault_irq(void) { tf_cpu.faultmask = 0u; }
static inline void __disable_fault_irq(void) { tf_cpu.faultmask = 1u; }
static inline uint32_t __get_PRIMASK(void) { return tf_cpu.primask; }
static inline void __set_PRIMASK(uint32_t v) { tf_cpu.primask = v; }
static inline uint32_t __get_FAULTMASK(void) { return tf_cpu.faultmask; }
static inline void __set_FAULTMASK(uint32_t v) { tf_cpu.faultmask = v; }
static inline uint32_t __get_BASEPRI(void) { return tf_cpu.basepri; }
static inline void __set_BASEPRI(uint32_t v) { tf_cpu.basepri = v; }
static inline void __set_BASEPRI_MAX(uint32_t v) { if (v && (!tf_cpu.basepri || v < tf_cpu.basepri)) tf_cpu.basepri = v; }
static inline uint32_t __get_CONTROL(void) { return tf_cpu.control; }
static inline void __set_CONTROL(uint32_t v) { tf_cpu.control = v; }
static inline uint32_t __get_MSP(void) { return tf_cpu.msp; }
static inline void __set_MSP(uint32_t v) { tf_cpu.msp = v; }
static inline uint32_t __get_PSP(void) { return tf_cpu.psp; }
static inline void __set_PSP(uint32_t v) { tf_cpu.psp = v; }
static inline uint32_t __get_IPSR(void) { return 0u; }
static inline uint32_t __get_APSR(void) { return 0u; }
static inline uint32_t __get_xPSR(void) { return 0u; }
static inline uint32_t __get_FPSCR(void) { return 0u; }
static inline void __set_FPSCR(uint32_t v) { (void)v; }
#endif
'''

CPU_C = '#include "cmsis_compiler.h"\ntf_cpu_t tf_cpu;\n'

AVR_SFR = r'''
/* The toolchain's definitions, with register access redirected to an ordinary array on the host. */
#include_next <avr/sfr_defs.h>
#include <stdint.h>
#include "tracefold_host.h"
#undef _MMIO_BYTE
#undef _MMIO_WORD
#undef _MMIO_DWORD
#undef _SFR_MEM_ADDR
#undef _SFR_IO_REG_P
#define _MMIO_BYTE(mem_addr) (*(volatile uint8_t *)(tf_avr_io + (mem_addr)))
#define _MMIO_WORD(mem_addr) (*(volatile uint16_t *)(tf_avr_io + (mem_addr)))
#define _MMIO_DWORD(mem_addr) (*(volatile uint32_t *)(tf_avr_io + (mem_addr)))
#define _SFR_MEM_ADDR(sfr) ((uint16_t)((volatile uint8_t *)&(sfr) - tf_avr_io))
#define _SFR_IO_REG_P(sfr) (_SFR_MEM_ADDR(sfr) < 0x40 + __SFR_OFFSET)
'''

AVR_FILES = {
    'avr/interrupt.h': '#ifndef TF_AVR_INTERRUPT_H\n#define TF_AVR_INTERRUPT_H\n#include <avr/io.h>\nextern volatile uint8_t tf_avr_interrupts;\n'
                       '#define sei() (tf_avr_interrupts = 1)\n#define cli() (tf_avr_interrupts = 0)\n'
                       '/* An interrupt handler becomes a normal function the test can call. */\n'
                       '#define ISR(vector, ...) void vector(void); void vector(void)\n#define ISR_BLOCK\n#define ISR_NOBLOCK\n#define ISR_NAKED\n'
                       '#define ISR_ALIASOF(v)\n#define EMPTY_INTERRUPT(vector) void vector(void) {}\n#define reti()\n#endif\n',
    'avr/pgmspace.h': '#ifndef TF_AVR_PGMSPACE_H\n#define TF_AVR_PGMSPACE_H\n#include <stdint.h>\n#include <string.h>\n#define PROGMEM\n#define PGM_P const char *\n'
                      '#define PSTR(s) (s)\n#define pgm_read_byte(a) (*(const uint8_t *)(a))\n#define pgm_read_word(a) (*(const uint16_t *)(a))\n'
                      '#define pgm_read_dword(a) (*(const uint32_t *)(a))\n#define pgm_read_float(a) (*(const float *)(a))\n#define pgm_read_ptr(a) (*(void * const *)(a))\n'
                      '#define pgm_read_byte_near pgm_read_byte\n#define pgm_read_word_near pgm_read_word\n#define memcpy_P memcpy\n#define strcpy_P strcpy\n'
                      '#define strncpy_P strncpy\n#define strcmp_P strcmp\n#define strlen_P strlen\n#define sprintf_P sprintf\n#define snprintf_P snprintf\n#endif\n',
    'util/delay.h': '#ifndef TF_UTIL_DELAY_H\n#define TF_UTIL_DELAY_H\nvoid _delay_ms(double ms);\nvoid _delay_us(double us);\n#endif\n',
    'avr/wdt.h': '#ifndef TF_AVR_WDT_H\n#define TF_AVR_WDT_H\n#include <stdint.h>\nvoid wdt_enable(uint8_t timeout);\nvoid wdt_disable(void);\nvoid wdt_reset(void);\n'
                 '#define WDTO_15MS 0\n#define WDTO_30MS 1\n#define WDTO_60MS 2\n#define WDTO_120MS 3\n#define WDTO_250MS 4\n#define WDTO_500MS 5\n#define WDTO_1S 6\n'
                 '#define WDTO_2S 7\n#define WDTO_4S 8\n#define WDTO_8S 9\n#endif\n',
    'avr/sleep.h': '#ifndef TF_AVR_SLEEP_H\n#define TF_AVR_SLEEP_H\n#include <stdint.h>\nvoid set_sleep_mode(uint8_t mode);\nvoid sleep_mode(void);\nvoid sleep_enable(void);\n'
                   'void sleep_disable(void);\nvoid sleep_cpu(void);\n#define SLEEP_MODE_IDLE 0\n#define SLEEP_MODE_PWR_DOWN 2\n#define SLEEP_MODE_PWR_SAVE 3\n'
                   '#define SLEEP_MODE_STANDBY 6\n#endif\n',
    'avr/eeprom.h': '#ifndef TF_AVR_EEPROM_H\n#define TF_AVR_EEPROM_H\n#include <stdint.h>\n#include <stddef.h>\n#define EEMEM\n'
                    'uint8_t eeprom_read_byte(const uint8_t *p);\nvoid eeprom_write_byte(uint8_t *p, uint8_t v);\nvoid eeprom_update_byte(uint8_t *p, uint8_t v);\n'
                    'uint16_t eeprom_read_word(const uint16_t *p);\nvoid eeprom_write_word(uint16_t *p, uint16_t v);\nvoid eeprom_update_word(uint16_t *p, uint16_t v);\n'
                    'uint32_t eeprom_read_dword(const uint32_t *p);\nvoid eeprom_write_dword(uint32_t *p, uint32_t v);\nvoid eeprom_update_dword(uint32_t *p, uint32_t v);\n'
                    'void eeprom_read_block(void *d, const void *s, size_t n);\nvoid eeprom_write_block(const void *s, void *d, size_t n);\n'
                    'void eeprom_update_block(const void *s, void *d, size_t n);\n#endif\n',
    'avr/sfr_defs.h': AVR_SFR,
}
AVR_C = '#include <stdint.h>\nvolatile uint8_t tf_avr_interrupts;\n'

ARDUINO_H = r'''
#ifndef TF_ARDUINO_H
#define TF_ARDUINO_H
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#include <string.h>
#include <math.h>
#include <stdlib.h>
#include <stdio.h>
#include <ctype.h>
#include <time.h>
#include "tracefold_host.h"
#ifndef ARDUINO
#define ARDUINO 10819
#endif
#if defined(ARDUINO_ARCH_AVR) && __has_include(<avr/io.h>)
/* AVR boards: the chip's registers (backed by memory) and interrupt switches, as the real Arduino.h provides. */
#include <avr/io.h>
#include <avr/interrupt.h>
#endif
#if (defined(ESP32) || defined(ARDUINO_ARCH_ESP32)) && !defined(ESP_IDF_VERSION_VAL)
/* The ESP32 Arduino core (3.x, built on ESP-IDF 5.1) brings the IDF version macros into every sketch. */
#define ESP_IDF_VERSION_VAL(major, minor, patch) (((major) << 16) | ((minor) << 8) | (patch))
#define ESP_IDF_VERSION ESP_IDF_VERSION_VAL(5, 1, 0)
#endif
#ifndef NUM_DIGITAL_PINS
#define NUM_DIGITAL_PINS 40
#endif
#ifndef NUM_ANALOG_INPUTS
#define NUM_ANALOG_INPUTS 12
#endif
#ifndef NOT_A_PIN
#define NOT_A_PIN 0
#define NOT_A_PORT 0
#define NOT_AN_INTERRUPT -1
#endif
typedef uint8_t byte;
typedef bool boolean;
typedef unsigned int word;
#define HIGH 0x1
#define LOW 0x0
#define INPUT 0x0
#define OUTPUT 0x1
#define INPUT_PULLUP 0x2
#define INPUT_PULLDOWN 0x09
#define OUTPUT_OPEN_DRAIN 0x13
#define ANALOG 0xC0
#define LED_BUILTIN 13
#define CHANGE 1
#define FALLING 2
#define RISING 3
#define ONLOW 4
#define ONHIGH 5
#define A0 14
#define A1 15
#define A2 16
#define A3 17
#define A4 18
#define A5 19
#define A6 20
#define A7 21
#define PI 3.1415926535897932384626433832795
#define HALF_PI 1.5707963267948966192313216916398
#define TWO_PI 6.283185307179586476925286766559
#define DEG_TO_RAD 0.017453292519943295769236907684886
#define RAD_TO_DEG 57.295779513082320876798154814105
#define radians(deg) ((deg) * DEG_TO_RAD)
#define degrees(rad) ((rad) * RAD_TO_DEG)
#define sq(x) ((x) * (x))
#define constrain(amt, low, high) ((amt) < (low) ? (low) : ((amt) > (high) ? (high) : (amt)))
#define bitRead(value, bit) (((value) >> (bit)) & 0x01)
#define bitSet(value, bit) ((value) |= (1UL << (bit)))
#define bitClear(value, bit) ((value) &= ~(1UL << (bit)))
#define bitWrite(value, bit, bitvalue) ((bitvalue) ? bitSet(value, bit) : bitClear(value, bit))
#define bit(b) (1UL << (b))
#define lowByte(w) ((uint8_t)((w) & 0xff))
#define highByte(w) ((uint8_t)((w) >> 8))
#define digitalPinToInterrupt(p) (p)
#define F(s) (s)
#define PSTR(s) (s)
#define PROGMEM
#define PGM_P const char *
#define pgm_read_byte(addr) (*(const unsigned char *)(addr))
#define pgm_read_word(addr) (*(const unsigned short *)(addr))
#define pgm_read_dword(addr) (*(const unsigned long *)(addr))
#define pgm_read_float(addr) (*(const float *)(addr))
#define pgm_read_ptr(addr) (*(void *const *)(addr))
#define strlen_P strlen
#define strcpy_P strcpy
#define strncpy_P strncpy
#define strcmp_P strcmp
#define strncmp_P strncmp
#define memcpy_P memcpy
#define sprintf_P sprintf
#define snprintf_P snprintf
#define IRAM_ATTR
#define ICACHE_RAM_ATTR
#define DRAM_ATTR
#define RTC_DATA_ATTR
#define WORD_ALIGNED_ATTR
#ifdef __cplusplus
extern "C" {
#endif
void pinMode(uint8_t pin, uint8_t mode);
void digitalWrite(uint8_t pin, uint8_t val);
int digitalRead(uint8_t pin);
int analogRead(uint8_t pin);
void analogWrite(uint8_t pin, int val);
void analogReadResolution(uint8_t bits);
uint32_t analogReadMilliVolts(uint8_t pin);
unsigned long millis(void);
unsigned long micros(void);
void delay(unsigned long ms);
void delayMicroseconds(unsigned int us);
void yield(void);
void attachInterrupt(uint8_t interrupt, void (*isr)(void), int mode);
void detachInterrupt(uint8_t interrupt);
void tone(uint8_t pin, unsigned int frequency, unsigned long duration);
void noTone(uint8_t pin);
unsigned long pulseIn(uint8_t pin, uint8_t state, unsigned long timeout);
uint8_t shiftIn(uint8_t data_pin, uint8_t clock_pin, uint8_t bit_order);
void shiftOut(uint8_t data_pin, uint8_t clock_pin, uint8_t bit_order, uint8_t val);
void interrupts(void);
void noInterrupts(void);
void randomSeed(unsigned long seed);
int64_t esp_timer_get_time(void);
#ifdef __cplusplus
}
long map(long x, long in_min, long in_max, long out_min, long out_max);
long random(long howbig);
long random(long howsmall, long howbig);
#include "tf_arduino_core.h"
#endif
#endif
'''
ARDUINO_CORE_H = r'''/* Tracefold stand-in for the Arduino / ESP32 Arduino core (C++ part): String, Print/Stream, Serial, Wire, SPI, WiFi,
 * EEPROM, Preferences and ESP. Everything runs in memory; tests can read what was sent and queue what is received:
 *   Serial.output / Serial.input, Wire.sent / Wire.incoming, SPI.sent / SPI.incoming, WiFi.state, client.sent / client.received */
#pragma once
#include <algorithm>
#include <cctype>
#include <cstdarg>
#include <cstdlib>
#include <iterator>
#include <cstdio>
#include <cstring>
#include <cmath>
#include <functional>
#include <memory>
#include <map>
#include <string>
#include <type_traits>
#include <vector>

#define DEC 10
#define HEX 16
#define OCT 8
#define BIN 2

template <class A, class B> inline auto min(const A& a, const B& b) -> decltype(a < b ? a : b) { return b < a ? b : a; }
template <class A, class B> inline auto max(const A& a, const B& b) -> decltype(a < b ? a : b) { return a < b ? b : a; }

class __FlashStringHelper;
#undef F
#define F(s) (reinterpret_cast<const __FlashStringHelper *>(s))
#define FPSTR(p) (reinterpret_cast<const __FlashStringHelper *>(p))

inline std::string tf_number(unsigned long long v, int base) {
    if (base < 2 || base > 36) base = 10;
    if (v == 0) return "0";
    std::string s;
    while (v) { int d = (int)(v % base); s.insert(s.begin(), (char)(d < 10 ? '0' + d : 'A' + d - 10)); v /= base; }
    return s;
}
inline std::string tf_signed(long long v, int base) {
    if (base == 10 && v < 0) return "-" + tf_number((unsigned long long)(-(v + 1)) + 1, 10);
    return tf_number((unsigned long long)v, base);
}
inline std::string tf_float(double v, int digits) {
    char b[64];
    std::snprintf(b, sizeof b, "%.*f", digits < 0 ? 2 : digits, v);
    return b;
}

class String {
public:
    String(const char *s = "") : s_(s ? s : "") {}
    String(const std::string &s) : s_(s) {}
    String(const __FlashStringHelper *f) : s_(f ? reinterpret_cast<const char *>(f) : "") {}
    String(const String &) = default;
    String(String &&) = default;
    String &operator=(const String &) = default;
    String &operator=(String &&) = default;
    String &operator=(const char *s) { s_ = s ? s : ""; return *this; }
    explicit String(char c) : s_(1, c) {}
    explicit String(unsigned char v, unsigned char base = 10) : s_(tf_number(v, base)) {}
    explicit String(int v, unsigned char base = 10) : s_(tf_signed(v, base)) {}
    explicit String(unsigned int v, unsigned char base = 10) : s_(tf_number(v, base)) {}
    explicit String(long v, unsigned char base = 10) : s_(tf_signed(v, base)) {}
    explicit String(unsigned long v, unsigned char base = 10) : s_(tf_number(v, base)) {}
    explicit String(long long v, unsigned char base = 10) : s_(tf_signed(v, base)) {}
    explicit String(unsigned long long v, unsigned char base = 10) : s_(tf_number(v, base)) {}
    explicit String(float v, unsigned char decimals = 2) : s_(tf_float(v, decimals)) {}
    explicit String(double v, unsigned char decimals = 2) : s_(tf_float(v, decimals)) {}

    unsigned int length() const { return (unsigned int)s_.size(); }
    bool isEmpty() const { return s_.empty(); }
    const char *c_str() const { return s_.c_str(); }
    const std::string &str() const { return s_; }
    bool reserve(unsigned int n) { s_.reserve(n); return true; }
    char charAt(unsigned int i) const { return i < s_.size() ? s_[i] : 0; }
    void setCharAt(unsigned int i, char c) { if (i < s_.size()) s_[i] = c; }
    char operator[](unsigned int i) const { return charAt(i); }
    char &operator[](unsigned int i) { static char dummy; return i < s_.size() ? s_[i] : (dummy = 0); }
    char *begin() { return &s_[0]; }
    char *end() { return &s_[0] + s_.size(); }
    const char *begin() const { return s_.c_str(); }
    const char *end() const { return s_.c_str() + s_.size(); }

    bool concat(const String &o) { s_ += o.s_; return true; }
    bool concat(const char *o) { if (!o) return false; s_ += o; return true; }
    bool concat(const __FlashStringHelper *o) { return concat(reinterpret_cast<const char *>(o)); }
    bool concat(char c) { s_ += c; return true; }
    bool concat(bool v) { s_ += v ? "1" : "0"; return true; }
    template <class T, typename std::enable_if<std::is_arithmetic<T>::value, int>::type = 0> bool concat(T v) { s_ += String(v).s_; return true; }
    template <class T> String &operator+=(const T &v) { concat(v); return *this; }
    friend String operator+(const char *a, const String &b) { String r(a); r += b; return r; }
    friend String operator+(const __FlashStringHelper *a, const String &b) { String r(a); r += b; return r; }
    template <class T> friend String operator+(String a, const T &b) { a += b; return a; }

    int compareTo(const String &o) const { return s_.compare(o.s_); }
    bool equals(const String &o) const { return s_ == o.s_; }
    bool equals(const char *o) const { return o && s_ == o; }
    bool equalsIgnoreCase(const String &o) const {
        if (s_.size() != o.s_.size()) return false;
        for (size_t i = 0; i < s_.size(); i++) if (std::tolower((unsigned char)s_[i]) != std::tolower((unsigned char)o.s_[i])) return false;
        return true;
    }
    bool operator==(const String &o) const { return s_ == o.s_; }
    bool operator==(const char *o) const { return equals(o); }
    bool operator!=(const String &o) const { return s_ != o.s_; }
    bool operator!=(const char *o) const { return !equals(o); }
    bool operator<(const String &o) const { return s_ < o.s_; }
    bool operator>(const String &o) const { return s_ > o.s_; }
    bool operator<=(const String &o) const { return s_ <= o.s_; }
    bool operator>=(const String &o) const { return s_ >= o.s_; }
    bool startsWith(const String &p, unsigned int from = 0) const { return from <= s_.size() && s_.compare(from, p.s_.size(), p.s_) == 0; }
    bool endsWith(const String &p) const { return p.s_.size() <= s_.size() && s_.compare(s_.size() - p.s_.size(), p.s_.size(), p.s_) == 0; }
    int indexOf(char c, unsigned int from = 0) const { auto p = s_.find(c, from); return p == std::string::npos ? -1 : (int)p; }
    int indexOf(const String &t, unsigned int from = 0) const { auto p = s_.find(t.s_, from); return p == std::string::npos ? -1 : (int)p; }
    int lastIndexOf(char c) const { auto p = s_.rfind(c); return p == std::string::npos ? -1 : (int)p; }
    int lastIndexOf(const String &t) const { auto p = s_.rfind(t.s_); return p == std::string::npos ? -1 : (int)p; }
    String substring(unsigned int from) const { return from >= s_.size() ? String() : String(s_.substr(from)); }
    String substring(unsigned int from, unsigned int to) const {
        if (from > to) std::swap(from, to);
        if (from >= s_.size()) return String();
        return String(s_.substr(from, std::min<size_t>(to, s_.size()) - from));
    }
    void replace(char a, char b) { std::replace(s_.begin(), s_.end(), a, b); }
    void replace(const String &a, const String &b) {
        if (a.s_.empty()) return;
        size_t p = 0;
        while ((p = s_.find(a.s_, p)) != std::string::npos) { s_.replace(p, a.s_.size(), b.s_); p += b.s_.size(); }
    }
    void remove(unsigned int index) { if (index < s_.size()) s_.erase(index); }
    void remove(unsigned int index, unsigned int count) { if (index < s_.size()) s_.erase(index, count); }
    void toLowerCase() { for (auto &c : s_) c = (char)std::tolower((unsigned char)c); }
    void toUpperCase() { for (auto &c : s_) c = (char)std::toupper((unsigned char)c); }
    void trim() {
        size_t a = s_.find_first_not_of(" \t\r\n\f\v");
        if (a == std::string::npos) { s_.clear(); return; }
        s_ = s_.substr(a, s_.find_last_not_of(" \t\r\n\f\v") - a + 1);
    }
    long toInt() const { return std::strtol(s_.c_str(), nullptr, 10); }
    float toFloat() const { return std::strtof(s_.c_str(), nullptr); }
    double toDouble() const { return std::strtod(s_.c_str(), nullptr); }
    void toCharArray(char *buf, unsigned int size, unsigned int index = 0) const { getBytes((unsigned char *)buf, size, index); }
    void getBytes(unsigned char *buf, unsigned int size, unsigned int index = 0) const {
        if (!size || !buf) return;
        if (index >= s_.size()) { buf[0] = 0; return; }
        size_t n = std::min<size_t>(size - 1, s_.size() - index);
        std::memcpy(buf, s_.c_str() + index, n);
        buf[n] = 0;
    }

private:
    std::string s_;
};
typedef String StringSumHelper;

class Print;
class Printable {
public:
    virtual ~Printable() = default;
    virtual size_t printTo(Print &p) const = 0;
};

class Print {
public:
    virtual ~Print() = default;
    size_t print(const Printable &x) { return x.printTo(*this); }
    size_t println(const Printable &x) { size_t n = x.printTo(*this); return n + println(); }
    virtual size_t write(uint8_t c) = 0;
    virtual size_t write(const uint8_t *b, size_t n) { size_t k = 0; while (n--) k += write(*b++); return k; }
    size_t write(const char *s) { return s ? write((const uint8_t *)s, std::strlen(s)) : 0; }
    size_t write(const char *s, size_t n) { return write((const uint8_t *)s, n); }
    virtual void flush() {}
    virtual int availableForWrite() { return 64; }
    size_t print(const char *s) { return write(s); }
    size_t print(const String &s) { return write(s.c_str()); }
    size_t print(const __FlashStringHelper *s) { return write(reinterpret_cast<const char *>(s)); }
    size_t print(char c) { return write((uint8_t)c); }
    size_t print(unsigned char v, int base = DEC) { return write(tf_number(v, base).c_str()); }
    size_t print(int v, int base = DEC) { return write(tf_signed(v, base).c_str()); }
    size_t print(unsigned int v, int base = DEC) { return write(tf_number(v, base).c_str()); }
    size_t print(long v, int base = DEC) { return write(tf_signed(v, base).c_str()); }
    size_t print(unsigned long v, int base = DEC) { return write(tf_number(v, base).c_str()); }
    size_t print(long long v, int base = DEC) { return write(tf_signed(v, base).c_str()); }
    size_t print(unsigned long long v, int base = DEC) { return write(tf_number(v, base).c_str()); }
    size_t print(double v, int digits = 2) { return write(tf_float(v, digits).c_str()); }
    size_t print(bool v) { return write(v ? "1" : "0"); }
    size_t println() { return write("\r\n"); }
    template <class T> size_t println(const T &v) { size_t n = print(v); return n + println(); }
    template <class T> size_t println(const T &v, int format) { size_t n = print(v, format); return n + println(); }
    size_t printf(const char *format, ...) __attribute__((format(printf, 2, 3))) {
        char small[256];
        va_list args;
        va_start(args, format);
        int n = std::vsnprintf(small, sizeof small, format, args);
        va_end(args);
        if (n < 0) return 0;
        if ((size_t)n < sizeof small) return write((const uint8_t *)small, (size_t)n);
        std::vector<char> big((size_t)n + 1);
        va_start(args, format);
        std::vsnprintf(big.data(), big.size(), format, args);
        va_end(args);
        return write((const uint8_t *)big.data(), (size_t)n);
    }
};

class Stream : public Print {
public:
    virtual int available() = 0;
    virtual int read() = 0;
    virtual int peek() = 0;
    void setTimeout(unsigned long ms) { timeout_ = ms; }
    unsigned long getTimeout() const { return timeout_; }
    size_t readBytes(char *buf, size_t n) { size_t k = 0; while (k < n && available()) buf[k++] = (char)read(); return k; }
    size_t readBytes(uint8_t *buf, size_t n) { return readBytes((char *)buf, n); }
    size_t readBytesUntil(char end, char *buf, size_t n) {
        size_t k = 0;
        while (k < n && available()) { int c = read(); if (c == end) break; buf[k++] = (char)c; }
        return k;
    }
    String readString() { std::string s; while (available()) s += (char)read(); return String(s); }
    String readStringUntil(char end) { std::string s; while (available()) { int c = read(); if (c == end) break; s += (char)c; } return String(s); }
    bool find(const char *target) {
        size_t len = std::strlen(target), hit = 0;
        while (available()) { if (read() == target[hit]) { if (++hit == len) return true; } else hit = 0; }
        return false;
    }
    long parseInt() {
        while (available() && !(std::isdigit(peek()) || peek() == '-')) read();
        bool negative = false;
        long v = 0;
        if (available() && peek() == '-') { negative = true; read(); }
        while (available() && std::isdigit(peek())) v = v * 10 + (read() - '0');
        return negative ? -v : v;
    }
    float parseFloat() {
        while (available() && !(std::isdigit(peek()) || peek() == '-' || peek() == '.')) read();
        std::string s;
        while (available() && (std::isdigit(peek()) || peek() == '-' || peek() == '.')) s += (char)read();
        return std::strtof(s.c_str(), nullptr);
    }

private:
    unsigned long timeout_ = 1000;
};

/* An in-memory byte channel: what the module sends goes to `output`, what a test queues in `input` is received. */
class HardwareSerial : public Stream {
public:
    std::string output, input;
    unsigned long baud = 0;
    void begin(unsigned long b) { baud = b; }
    template <class... A> void begin(unsigned long b, A...) { baud = b; }
    void end() {}
    int available() override { return (int)input.size(); }
    int read() override { if (input.empty()) return -1; int c = (unsigned char)input[0]; input.erase(0, 1); return c; }
    int peek() override { return input.empty() ? -1 : (unsigned char)input[0]; }
    using Print::write;
    size_t write(uint8_t c) override { output.push_back((char)c); return 1; }
    size_t write(const uint8_t *b, size_t n) override { output.append((const char *)b, n); return n; }
    void setDebugOutput(bool) {}
    operator bool() const { return true; }
};
extern HardwareSerial Serial;
extern HardwareSerial Serial1;
extern HardwareSerial Serial2;

class TwoWire : public Stream {
public:
    std::vector<uint8_t> sent, incoming;
    uint8_t address = 0;
    uint8_t transmissionResult = 0; /* 0 = success; set 2 to simulate a missing device */
    template <class... A> bool begin(A...) { return true; }
    bool end() { return true; }
    void setClock(uint32_t) {}
    void beginTransmission(uint8_t a) { address = a; }
    void beginTransmission(int a) { address = (uint8_t)a; }
    uint8_t endTransmission(bool = true) { return transmissionResult; }
    size_t requestFrom(uint8_t a, size_t n, bool = true) { address = a; return std::min(n, incoming.size()); }
    size_t requestFrom(int a, int n) { return requestFrom((uint8_t)a, (size_t)n); }
    size_t requestFrom(int a, int n, int) { return requestFrom((uint8_t)a, (size_t)n); }
    using Print::write;
    size_t write(uint8_t c) override { sent.push_back(c); return 1; }
    size_t write(const uint8_t *b, size_t n) override { sent.insert(sent.end(), b, b + n); return n; }
    int available() override { return (int)incoming.size(); }
    int read() override { if (incoming.empty()) return -1; int c = incoming.front(); incoming.erase(incoming.begin()); return c; }
    int peek() override { return incoming.empty() ? -1 : incoming.front(); }
};
extern TwoWire Wire;
extern TwoWire Wire1;

#define SPI_MODE0 0
#define SPI_MODE1 1
#define SPI_MODE2 2
#define SPI_MODE3 3
#define MSBFIRST 1
#define LSBFIRST 0
struct SPISettings {
    uint32_t clock = 1000000; uint8_t order = MSBFIRST; uint8_t mode = SPI_MODE0;
    SPISettings() = default;
    SPISettings(uint32_t c, uint8_t o, uint8_t m) : clock(c), order(o), mode(m) {}
};
class SPIClass {
public:
    std::vector<uint8_t> sent, incoming;
    template <class... A> void begin(A...) {}
    void end() {}
    void beginTransaction(SPISettings) {}
    void endTransaction() {}
    void setFrequency(uint32_t) {}
    void setDataMode(uint8_t) {}
    void setBitOrder(uint8_t) {}
    uint8_t transfer(uint8_t c) { sent.push_back(c); if (incoming.empty()) return 0; uint8_t r = incoming.front(); incoming.erase(incoming.begin()); return r; }
    void transfer(void *buf, size_t n) { uint8_t *b = (uint8_t *)buf; for (size_t i = 0; i < n; i++) b[i] = transfer(b[i]); }
    uint16_t transfer16(uint16_t v) { uint16_t hi = transfer((uint8_t)(v >> 8)); return (uint16_t)((hi << 8) | transfer((uint8_t)v)); }
};
extern SPIClass SPI;

class IPAddress {
public:
    IPAddress() {}
    IPAddress(uint8_t a, uint8_t b, uint8_t c, uint8_t d) : b_{a, b, c, d} {}
    IPAddress(uint32_t v) { std::memcpy(b_, &v, 4); }
    uint8_t operator[](int i) const { return b_[i & 3]; }
    uint8_t &operator[](int i) { return b_[i & 3]; }
    operator uint32_t() const { uint32_t v; std::memcpy(&v, b_, 4); return v; }
    bool operator==(const IPAddress &o) const { return std::memcmp(b_, o.b_, 4) == 0; }
    String toString() const { char s[16]; std::snprintf(s, sizeof s, "%u.%u.%u.%u", b_[0], b_[1], b_[2], b_[3]); return String(s); }
    bool fromString(const char *s) { unsigned a, b, c, d; if (std::sscanf(s, "%u.%u.%u.%u", &a, &b, &c, &d) != 4) return false; *this = IPAddress(a, b, c, d); return true; }

private:
    uint8_t b_[4] = {0, 0, 0, 0};
};

class Client : public Stream {
public:
    std::string sent, received;
    bool open = false;
    int connectResult = 1;
    virtual int connect(IPAddress, uint16_t) { open = connectResult > 0; return connectResult; }
    virtual int connect(const char *, uint16_t) { open = connectResult > 0; return connectResult; }
    using Print::write;
    size_t write(uint8_t c) override { sent.push_back((char)c); return 1; }
    size_t write(const uint8_t *b, size_t n) override { sent.append((const char *)b, n); return n; }
    int available() override { return (int)received.size(); }
    int read() override { if (received.empty()) return -1; int c = (unsigned char)received[0]; received.erase(0, 1); return c; }
    int read(uint8_t *buf, size_t n) { return (int)readBytes(buf, n); }
    int peek() override { return received.empty() ? -1 : (unsigned char)received[0]; }
    virtual void stop() { open = false; }
    virtual uint8_t connected() { return open; }
    operator bool() { return open; }
};
class WiFiClient : public Client {};
class WiFiServer {
public:
    explicit WiFiServer(uint16_t p = 80) : port(p) {}
    uint16_t port;
    WiFiClient pending;
    void begin(uint16_t p = 0) { if (p) port = p; }
    void setNoDelay(bool) {}
    WiFiClient available() { WiFiClient c = pending; pending = WiFiClient(); return c; }
    WiFiClient accept() { return available(); }
    bool hasClient() { return pending.connected(); }
    operator bool() { return true; }
    void stop() {}
    void end() {}
    void close() {}
};

typedef enum { WL_IDLE_STATUS = 0, WL_NO_SSID_AVAIL = 1, WL_SCAN_COMPLETED = 2, WL_CONNECTED = 3, WL_CONNECT_FAILED = 4,
               WL_CONNECTION_LOST = 5, WL_DISCONNECTED = 6, WL_NO_SHIELD = 255 } wl_status_t;
typedef enum { WIFI_OFF = 0, WIFI_STA = 1, WIFI_AP = 2, WIFI_AP_STA = 3 } wifi_mode_t;
class WiFiClass {
public:
    wl_status_t state = WL_DISCONNECTED;
    int rssi = -60;
    wifi_mode_t currentMode = WIFI_OFF;
    String hostname = "esp32", ssid = "";
    IPAddress ip = IPAddress(192, 168, 1, 50);
    template <class... A> wl_status_t begin(const char *s = nullptr, A...) { if (s) ssid = s; return state; }
    wl_status_t status() const { return state; }
    bool isConnected() const { return state == WL_CONNECTED; }
    bool disconnect(bool = false, bool = false) { state = WL_DISCONNECTED; return true; }
    bool reconnect() { return true; }
    bool mode(wifi_mode_t m) { currentMode = m; return true; }
    bool mode(int m) { currentMode = (wifi_mode_t)m; return true; }
    wifi_mode_t getMode() const { return currentMode; }
    bool setHostname(const char *h) { hostname = h; return true; }
    const char *getHostname() const { return hostname.c_str(); }
    void setAutoReconnect(bool) {}
    void setSleep(bool) {}
    void persistent(bool) {}
    IPAddress localIP() const { return ip; }
    String SSID() const { return ssid; }
    int8_t RSSI() const { return (int8_t)rssi; }
    String macAddress() const { return String("24:0A:C4:00:00:01"); }
    template <class... A> bool softAP(A...) { return true; }
    IPAddress softAPIP() const { return IPAddress(192, 168, 4, 1); }
};
extern WiFiClass WiFi;

class EEPROMClass {
public:
    uint8_t data[4096] = {};
    size_t size = 4096;
    bool begin(size_t n = 4096) { size = n > sizeof data ? sizeof data : n; return true; }
    void end() {}
    bool commit() { return true; }
    uint8_t read(int a) const { return a >= 0 && (size_t)a < size ? data[a] : 0; }
    void write(int a, uint8_t v) { if (a >= 0 && (size_t)a < size) data[a] = v; }
    void update(int a, uint8_t v) { write(a, v); }
    uint8_t &operator[](int a) { return data[(size_t)a % sizeof data]; }
    size_t length() const { return size; }
    template <class T> T &get(int a, T &v) const { if (a >= 0 && a + sizeof(T) <= size) std::memcpy(&v, data + a, sizeof(T)); return v; }
    template <class T> const T &put(int a, const T &v) { if (a >= 0 && a + sizeof(T) <= size) std::memcpy(data + a, &v, sizeof(T)); return v; }
};
extern EEPROMClass EEPROM;

/* ESP32 Preferences: one in-memory store shared by all instances, so values survive end()/begin() like flash does. */
class Preferences {
public:
    static std::map<std::string, std::string> &store() { static std::map<std::string, std::string> s; return s; }
    bool begin(const char *name, bool readOnly = false, const char * = nullptr) { ns_ = name ? name : ""; readOnly_ = readOnly; return true; }
    void end() {}
    bool clear() { auto &s = store(); for (auto it = s.begin(); it != s.end();) it = it->first.rfind(ns_ + "/", 0) == 0 ? s.erase(it) : std::next(it); return true; }
    bool remove(const char *key) { return store().erase(k(key)) > 0; }
    bool isKey(const char *key) const { return store().count(k(key)) > 0; }
    size_t putString(const char *key, const String &v) { return put(key, v.c_str()); }
    size_t putString(const char *key, const char *v) { return put(key, v ? v : ""); }
    String getString(const char *key, const String &d = String()) const { auto it = store().find(k(key)); return it == store().end() ? d : String(it->second); }
    size_t putBool(const char *key, bool v) { return put(key, v ? "1" : "0"); }
    bool getBool(const char *key, bool d = false) const { return num(key, d) != 0; }
    size_t putInt(const char *key, int32_t v) { return put(key, std::to_string(v)); }
    int32_t getInt(const char *key, int32_t d = 0) const { return (int32_t)num(key, d); }
    size_t putUInt(const char *key, uint32_t v) { return put(key, std::to_string(v)); }
    uint32_t getUInt(const char *key, uint32_t d = 0) const { return (uint32_t)num(key, d); }
    size_t putLong(const char *key, int32_t v) { return putInt(key, v); }
    int32_t getLong(const char *key, int32_t d = 0) const { return getInt(key, d); }
    size_t putULong(const char *key, uint32_t v) { return putUInt(key, v); }
    uint32_t getULong(const char *key, uint32_t d = 0) const { return getUInt(key, d); }
    size_t putUChar(const char *key, uint8_t v) { return putUInt(key, v); }
    uint8_t getUChar(const char *key, uint8_t d = 0) const { return (uint8_t)num(key, d); }
    size_t putShort(const char *key, int16_t v) { return putInt(key, v); }
    int16_t getShort(const char *key, int16_t d = 0) const { return (int16_t)num(key, d); }
    size_t putFloat(const char *key, float v) { return put(key, tf_float(v, 9)); }
    float getFloat(const char *key, float d = 0) const { return (float)num(key, d); }
    size_t putDouble(const char *key, double v) { return put(key, tf_float(v, 17)); }
    double getDouble(const char *key, double d = 0) const { return (double)num(key, d); }
    size_t freeEntries() const { return 500; }

private:
    std::string ns_;
    bool readOnly_ = false;
    std::string k(const char *key) const { return ns_ + "/" + (key ? key : ""); }
    size_t put(const char *key, const std::string &v) { if (readOnly_) return 0; store()[k(key)] = v; return v.size() ? v.size() : 1; }
    long double num(const char *key, long double d) const { auto it = store().find(k(key)); return it == store().end() ? d : std::strtold(it->second.c_str(), nullptr); }
};

class EspClass {
public:
    uint32_t freeHeap = 200000;
    bool restarted = false;
    uint32_t getFreeHeap() const { return freeHeap; }
    uint32_t getHeapSize() const { return 320000; }
    uint32_t getMinFreeHeap() const { return freeHeap; }
    uint32_t getMaxAllocHeap() const { return freeHeap; }
    uint32_t getCpuFreqMHz() const { return 240; }
    uint64_t getEfuseMac() const { return 0x0100C40A24ull; }
    uint32_t getChipId() const { return 0x00C40A24; }
    const char *getSdkVersion() const { return "tracefold"; }
    const char *getChipModel() const { return "ESP32"; }
    uint32_t getFlashChipSize() const { return 4 * 1024 * 1024; }
    void restart() { restarted = true; }
};
extern EspClass ESP;

/* Flash file systems (LittleFS, SPIFFS, SD) kept in memory: a test can put a file with FS::files["/name"] = "..." and read
   what the module wrote the same way. */
namespace fs {
enum SeekMode { SeekSet = 0, SeekCur = 1, SeekEnd = 2 };
class File : public Stream {
public:
    File() = default;
    File(std::string *data, std::string path, bool writing) : data_(data), path_(std::move(path)), writing_(writing) {}
    size_t write(uint8_t c) override { if (!data_ || !writing_) return 0; data_->insert(pos_++, 1, (char)c); return 1; }
    size_t write(const uint8_t *b, size_t n) override { size_t k = 0; while (n--) k += write(*b++); return k; }
    using Print::write;
    int available() override { return data_ ? (int)(data_->size() - pos_) : 0; }
    int read() override { return available() > 0 ? (unsigned char)(*data_)[pos_++] : -1; }
    int peek() override { return available() > 0 ? (unsigned char)(*data_)[pos_] : -1; }
    size_t read(uint8_t *buf, size_t n) { return readBytes(buf, n); }
    bool seek(uint32_t p, SeekMode mode = SeekSet) {
        if (!data_) return false;
        size_t target = mode == SeekSet ? p : mode == SeekCur ? pos_ + p : data_->size() + p;
        if (target > data_->size()) return false;
        pos_ = target; return true;
    }
    size_t position() const { return pos_; }
    size_t size() const { return data_ ? data_->size() : 0; }
    void close() { data_ = nullptr; }
    const char *path() const { return path_.c_str(); }
    const char *name() const { size_t at = path_.rfind('/'); return path_.c_str() + (at == std::string::npos ? 0 : at + 1); }
    bool isDirectory() const { return false; }
    File openNextFile() { return File(); }
    operator bool() const { return data_ != nullptr; }
private:
    std::string *data_ = nullptr;
    std::string path_;
    bool writing_ = false;
    size_t pos_ = 0;
};
class FS {
public:
    std::map<std::string, std::string> files;
    bool mounted = false, failMount = false;
    bool begin(bool = false, const char * = "/", uint8_t = 10, const char * = nullptr) { mounted = !failMount; return mounted; }
    void end() { mounted = false; }
    bool format() { files.clear(); return true; }
    File open(const char *path, const char *mode = "r", bool create = false) {
        std::string m = mode ? mode : "r";
        if (m[0] == 'r' && m.find('+') == std::string::npos) {
            auto it = files.find(path);
            return it == files.end() ? File() : File(&it->second, path, false);
        }
        std::string &data = files[path];
        if (m[0] == 'w') data.clear();
        File f(&data, path, true);
        if (m[0] == 'a') f.seek(0, SeekEnd);
        return f;
    }
    File open(const String &path, const char *mode = "r", bool create = false) { return open(path.c_str(), mode, create); }
    bool exists(const char *path) const { return files.count(path) > 0; }
    bool exists(const String &path) const { return exists(path.c_str()); }
    bool remove(const char *path) { return files.erase(path) > 0; }
    bool remove(const String &path) { return remove(path.c_str()); }
    bool rename(const char *a, const char *b) { auto it = files.find(a); if (it == files.end()) return false; files[b] = it->second; files.erase(a); return true; }
    bool mkdir(const char *) { return true; }
    bool rmdir(const char *) { return true; }
    size_t totalBytes() const { return 1500000; }
    size_t usedBytes() const { size_t n = 0; for (auto &f : files) n += f.second.size(); return n; }
};
}
using fs::File;
using fs::FS;
using fs::SeekMode;
using fs::SeekSet;
using fs::SeekCur;
using fs::SeekEnd;
extern fs::FS LittleFS, SPIFFS, SD;

/* Over-the-air updates: the module's callbacks are kept, so a test can call them (ArduinoOTA.endCallback() and so on). */
typedef enum { OTA_AUTH_ERROR, OTA_BEGIN_ERROR, OTA_CONNECT_ERROR, OTA_RECEIVE_ERROR, OTA_END_ERROR } ota_error_t;
class ArduinoOTAClass {
public:
    std::function<void()> startCallback, endCallback;
    std::function<void(unsigned int, unsigned int)> progressCallback;
    std::function<void(ota_error_t)> errorCallback;
    String hostname, password;
    uint16_t port = 3232;
    bool started = false;
    unsigned handled = 0;
    ArduinoOTAClass &onStart(std::function<void()> f) { startCallback = f; return *this; }
    ArduinoOTAClass &onEnd(std::function<void()> f) { endCallback = f; return *this; }
    ArduinoOTAClass &onProgress(std::function<void(unsigned int, unsigned int)> f) { progressCallback = f; return *this; }
    ArduinoOTAClass &onError(std::function<void(ota_error_t)> f) { errorCallback = f; return *this; }
    ArduinoOTAClass &setHostname(const char *h) { hostname = h; return *this; }
    ArduinoOTAClass &setPassword(const char *p) { password = p; return *this; }
    ArduinoOTAClass &setPasswordHash(const char *p) { password = p; return *this; }
    ArduinoOTAClass &setPort(uint16_t p) { port = p; return *this; }
    ArduinoOTAClass &setRebootOnSuccess(bool) { return *this; }
    ArduinoOTAClass &setMdnsEnabled(bool) { return *this; }
    String getHostname() { return hostname; }
    int getCommand() { return 0; }
    void begin() { started = true; }
    void end() { started = false; }
    void handle() { ++handled; }
};
extern ArduinoOTAClass ArduinoOTA;
'''
ARDUINO_CPP = ('#include "Arduino.h"\nHardwareSerial Serial, Serial1, Serial2;\nTwoWire Wire, Wire1;\nSPIClass SPI;\n'
               'WiFiClass WiFi;\nEEPROMClass EEPROM;\nEspClass ESP;\nfs::FS LittleFS, SPIFFS, SD;\nArduinoOTAClass ArduinoOTA;\n'
               'long map(long x, long a, long b, long c, long d) { return b == a ? c : (x - a) * (d - c) / (b - a) + c; }\n'
               '/* Repeatable random numbers, so test results do not change between runs. */\n'
               'static unsigned long tf_seed = 1;\nstatic long tf_next(void) { tf_seed = tf_seed * 1103515245ul + 12345ul; return (long)((tf_seed >> 16) & 0x7fff); }\n'
               'long random(long howbig) { return howbig > 0 ? tf_next() % howbig : 0; }\n'
               'long random(long howsmall, long howbig) { return howsmall >= howbig ? howsmall : howsmall + random(howbig - howsmall); }\n')


def write_shims(job):
    if SHIM.exists():
        shutil.rmtree(SHIM)
    (SHIM / 'family').mkdir(parents=True)
    (SHIM / 'tracefold_host.h').write_text(HOST_H)
    (WORK / 'support').mkdir(parents=True, exist_ok=True)
    (WORK / 'support' / 'tf_host.c').write_text(host_support(job))
    family = job.get('family', 'generic')
    if family == 'cortex-m':
        for name in ('cmsis_compiler.h', 'cmsis_gcc.h', 'cmsis_armcc.h', 'cmsis_armclang.h', 'cmsis_armclang_ltm.h', 'cmsis_iccarm.h'):
            (SHIM / 'family' / name).write_text(CMSIS_COMPILER)
        (WORK / 'support' / 'tf_cpu.c').write_text('#include "' + str(SHIM / 'family' / 'cmsis_compiler.h') + '"\ntf_cpu_t tf_cpu;\n')
    if family == 'avr':
        for name, content in AVR_FILES.items():
            target = SHIM / 'family' / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        (WORK / 'support' / 'tf_avr.c').write_text(AVR_C)
    if family == 'arduino' and arduino_avr(job):
        # An Arduino board with an AVR chip (Uno, Leonardo, Mega...): sketches and libraries also use its registers.
        for name, content in AVR_FILES.items():
            target = SHIM / 'family' / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        (WORK / 'support' / 'tf_avr.c').write_text(AVR_C)
    if family == 'arduino':
        (SHIM / 'family' / 'Arduino.h').write_text(ARDUINO_H)
        (SHIM / 'tf_arduino_first.h').write_text('#ifdef __cplusplus\n#include "Arduino.h"\n#endif\n')
        (SHIM / 'family' / 'tf_arduino_core.h').write_text(ARDUINO_CORE_H)
        # Core headers a sketch may include by name; all of them are provided by the Arduino.h stand-in.
        for name in ('WProgram.h', 'WString.h', 'Print.h', 'Stream.h', 'HardwareSerial.h', 'Wire.h', 'SPI.h', 'WiFi.h', 'WiFiClient.h',
                     'WiFiServer.h', 'IPAddress.h', 'Client.h', 'EEPROM.h', 'Preferences.h', 'Esp.h', 'pgmspace.h', 'avr/pgmspace.h',
                     'esp32-hal.h', 'esp32-hal-gpio.h', 'FS.h', 'LittleFS.h', 'SPIFFS.h', 'SD.h', 'ArduinoOTA.h'):
            (SHIM / 'family' / name).parent.mkdir(parents=True, exist_ok=True)
            (SHIM / 'family' / name).write_text('#pragma once\n#include "Arduino.h"\n')
        (WORK / 'support' / 'tf_arduino.cpp').write_text(ARDUINO_CPP)
    if family == 'cortex-m':
        shadow_cmsis(job)
    for rel, content in (job.get('shim_files') or {}).items():
        target = SHIM / 'project' / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)


def arduino_avr(job):
    return any(d.startswith('__AVR_') for d in job.get('defines', []))


CMSIS_NAMES = ('cmsis_compiler.h', 'cmsis_gcc.h', 'cmsis_armcc.h', 'cmsis_armclang.h', 'cmsis_armclang_ltm.h', 'cmsis_iccarm.h')


def shadow_cmsis(job):
    """A header like core_cm4.h includes "cmsis_compiler.h" from its own folder, ahead of any -I path. Such folders are
    mirrored with links, and only the compiler-specific CMSIS files are replaced by the host versions."""
    root = Path(job['root'])
    shadows = {}
    for index, rel in enumerate(job.get('include_dirs', []) + job.get('vendor_include_dirs', [])):
        folder = root / rel
        if not folder.is_dir() or not any((folder / name).is_file() for name in CMSIS_NAMES):
            continue
        mirror = WORK / 'shadow' / str(index)
        mirror.mkdir(parents=True, exist_ok=True)
        for item in folder.iterdir():
            if item.name in CMSIS_NAMES:
                (mirror / item.name).write_text(CMSIS_COMPILER)
            elif not (mirror / item.name).exists():
                (mirror / item.name).symlink_to(item)
        shadows[rel] = str(mirror)
    job['_shadow'] = shadows


def include_flags(job, module_dir=None):
    root = Path(job['root'])
    flags = ['-I' + str(SHIM / 'family'), '-I' + str(SHIM / 'project'), '-I' + str(SHIM)]
    if module_dir:
        flags.append('-iquote' + str(module_dir))
    shadow = job.get('_shadow', {})
    flags += ['-I' + shadow.get(d, str(root / d)) for d in job.get('include_dirs', [])]
    flags += ['-I' + shadow.get(d, str(root / d)) for d in job.get('vendor_include_dirs', [])]
    flags += ['-isystem' + d for d in job.get('system_include_dirs', [])]
    if job.get('family') == 'avr':
        # Only <avr/...> and <util/...> come from the AVR C library; the standard headers stay the host's.
        flags.append('-idirafter/usr/lib/avr/include')
    if job.get('family') == 'avr' or (job.get('family') == 'arduino' and arduino_avr(job)):
        # AVR address-space keywords (data kept in flash): on the PC all data is in ordinary memory.
        flags += ['-D__flash=', '-D__memx=']
    flags += ['-D' + d for d in job.get('defines', [])]
    if job.get('family') == 'arduino' and arduino_avr(job):
        flags.append('-idirafter/usr/lib/avr/include')
    flags += ['-include', str(SHIM / 'tracefold_host.h')]
    for forced in ('tf_dialect.h', 'tf_kconfig.h'):
        # tf_dialect.h: words of the vendor's compiler. tf_kconfig.h: settings of a Zephyr or ESP-IDF project.
        if (SHIM / 'project' / forced).exists():
            flags += ['-include', str(SHIM / 'project' / forced)]
    if job.get('family') == 'arduino':
        # The Arduino build brings Arduino.h into every C++ file through the framework headers, so project headers
        # may use String or F() without including it themselves.
        flags += ['-include', str(SHIM / 'tf_arduino_first.h')]
    if job.get('_sdk'):
        flags += ['-include', job['_sdk']]  # names of a vendor header that is not in the project, worked out from the code
    return flags


def is_cxx(path):
    return str(path).lower().endswith(CXX_EXT)


def compiler(path, job):
    if is_cxx(path):
        return ['g++', '-std=' + job.get('cxx_std', 'gnu++17'), '-x', 'c++']
    return ['gcc', '-std=' + job.get('c_std', 'gnu11')]


SAN_FLAGS = ['-fsanitize=address,undefined', '-fno-sanitize=alignment', '-fno-sanitize-recover=address']
# Position-dependent binaries: with PIE, GCC 12's memory checker can loop forever on newer kernels' address randomization.
BASE_FLAGS = ['-g', '-O0', '-w', '-fno-omit-frame-pointer', '-fno-common', '-fno-pie']


def base_flags(job):
    """Compiler flags for every build. With word_size 32, int, long and pointers have 4 bytes as on a 32-bit chip. Plain char,
    the size of enums and the alignment of 8-byte values follow the chip's compiler too: `char c = 0xFF; if (c == 0xFF)` is
    true on an ARM chip and false on a PC."""
    flags = BASE_FLAGS + (['-m32'] if int(job.get('word_size', 64)) == 32 else [])
    flags.append('-funsigned-char' if job.get('plain_char') == 'unsigned' else '-fsigned-char')
    if not job.get('_gtest'):  # GoogleTest is a compiled library: both sides must agree on the layout of its classes
        if job.get('short_enums'):
            flags.append('-fshort-enums')
        if job.get('align8') and int(job.get('word_size', 64)) == 32:
            flags.append('-malign-double')
    return flags


def plugin_flags(job, calls=None):
    """The compiler plugin that lets chip code run here: registers at low addresses, inline assembly, undeclared functions."""
    if not PLUGIN.exists():
        return []
    flags = [f'-fplugin={PLUGIN}', '-fplugin-arg-tf_chip_plugin-asm=1']
    if job.get('low_registers'):
        flags.append('-fplugin-arg-tf_chip_plugin-low=1')
    if calls:
        flags.append(f'-fplugin-arg-tf_chip_plugin-calls={calls}')
    return flags


def tail(text, n=4000):
    return text if len(text) <= n else '…' + text[-n:]


# ---------------------------------------------------------------- prototypes and fakes

def split_params(params):
    out, depth, cur = [], 0, ''
    for ch in params:
        if ch in '([':
            depth += 1
        elif ch in ')]':
            depth -= 1
        if ch == ',' and depth == 0:
            out.append(cur.strip())
            cur = ''
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def prototypes(source, job, module_dir):
    """Every function prototype visible in a C translation unit, via gcc -aux-info."""
    # One file per call: files are checked in parallel, and a shared file would mix their declarations.
    aux = WORK / f'aux-{uuid.uuid4().hex}.txt'
    sh(['gcc', '-std=' + job.get('c_std', 'gnu11'), *base_flags(job), *include_flags(job, module_dir), '-aux-info', str(aux), '-fsyntax-only', str(source)])
    found = {}
    if not aux.exists():
        return found
    text = aux.read_text(errors='replace')
    aux.unlink()
    for line in text.splitlines():
        line = re.sub(r'/\*.*?\*/', '', line).strip().rstrip(';').strip()
        if not line or '(' not in line or line.startswith('static'):
            continue
        line = re.sub(r'^extern\s+', '', line)
        match = re.match(r'^(.*?)\b([A-Za-z_]\w*)\s*\((.*)\)\s*$', line)
        if not match:
            continue
        ret, name, params = match.group(1).strip(), match.group(2), match.group(3).strip()
        ret = re.sub(r'\b(inline|__inline__|__inline|extern)\b', '', ret).strip()
        if not ret:
            continue
        found[name] = {'ret': ret, 'params': [] if params in ('', 'void') else split_params(params)}
    return found


def extern_variables(source, job, module_dir, names):
    code, text, _ = sh(['gcc', '-std=' + job.get('c_std', 'gnu11'), '-E', '-P', *include_flags(job, module_dir), str(source)]) if not is_cxx(source) else \
        sh(['g++', '-std=' + job.get('cxx_std', 'gnu++17'), '-x', 'c++', '-E', '-P', *include_flags(job, module_dir), str(source)])
    result = {}
    for name in names:
        match = re.search(r'(?:^|[;}\n])\s*extern\s+([^;{}()]*?)\b' + re.escape(name) + r'\s*(\[[^\]]*\])?\s*;', text)
        if match:
            result[name] = (match.group(1).strip(), match.group(2) or '')
    return result


TYPE_WORDS = {'int', 'char', 'long', 'short', 'unsigned', 'signed', 'float', 'double', 'void', 'bool', '_Bool', 'const', 'volatile',
              'struct', 'union', 'enum', 'restrict', '__restrict'}


def drop_name(param):
    """'const uint8_t *data' -> 'const uint8_t *'; arrays become pointers; type-only parameters stay."""
    param = re.sub(r'\s+', ' ', param.strip())
    if param in ('', 'void', '...') or '(' in param:
        return param
    match = re.match(r'^(.*?[\s\*&])([A-Za-z_]\w*)\s*((?:\[[^\]]*\])*)$', param)
    if match and match.group(2) not in TYPE_WORDS and re.search(r'[A-Za-z_]', match.group(1)):
        head = match.group(1).strip()
        if head.split()[-1] in ('struct', 'union', 'enum'):
            return param
        return head + (' *' if match.group(3) else '')
    return param


def declared_prototypes(source, job, module_dir, names=None):
    """Function declarations with C linkage, read from the preprocessed source (C or C++)."""
    cmd = (['g++', '-std=' + job.get('cxx_std', 'gnu++17'), '-x', 'c++'] if is_cxx(source) else ['gcc', '-std=' + job.get('c_std', 'gnu11')])
    code, text, _ = sh([*cmd, '-E', '-P', '-w', *include_flags(job, module_dir), str(source)], timeout=120)
    text = re.sub(r'__attribute__\s*\(\((?:[^()]|\([^()]*\))*\)\)', '', text)
    found = {}
    pattern = re.compile(r'(?:^|[;{}])\s*(?:extern\s+(?:"C"\s+)?)?([A-Za-z_][\w\s\*&:<>,]*?[\s\*&])([A-Za-z_]\w*)\s*\(((?:[^()]|\([^()]*\))*)\)\s*(?:noexcept\s*)?;', re.M)
    for match in pattern.finditer(text):
        ret, name, params = match.group(1).strip(), match.group(2), match.group(3).strip()
        if names is not None and name not in names:
            continue
        ret = re.sub(r'\b(static|inline|extern|virtual|explicit|constexpr)\b', '', ret).strip()
        if not ret or '::' in name or ret.split()[0] in ('return', 'else', 'typedef', 'case', 'goto', 'new', 'delete'):
            continue
        parts = [] if params in ('', 'void') else [drop_name(p) for p in split_params(params)]
        found.setdefault(name, {'ret': ret, 'params': parts})
    return found


def fake_declarations(symbols, protos):
    """FFF fake for each function; typedefs where a parameter is itself a function pointer."""
    typedefs, decls, defs, unresolved = [], [], [], []
    for name in symbols:
        proto = protos.get(name)
        if not proto:
            unresolved.append(name)
            continue
        params, vararg = [], False
        for index, param in enumerate(proto['params']):
            if param == '...':
                vararg = True
                continue
            if '(*' in param or '(^' in param:
                alias = f'tf_{name}_arg{index}_t'
                typedefs.append('typedef ' + re.sub(r'\(\s*\*\s*\w*\s*\)', f'(*{alias})', param, count=1) + ';')
                param = alias
            param = re.sub(r'\[\s*\w*\s*\]$', '*', param)
            params.append(param)
        if len(params) > 18:
            unresolved.append(name)
            continue
        ret = proto['ret']
        args = (', ' + ', '.join(params)) if params else ''
        if vararg:
            params_v = params + ['...']
            args = ', ' + ', '.join(params_v)
            kind = 'VOID_FUNC_VARARG' if ret == 'void' else 'VALUE_FUNC_VARARG'
        else:
            kind = 'VOID_FUNC' if ret == 'void' else 'VALUE_FUNC'
        head = name if ret == 'void' else ret + ', ' + name
        decls.append(f'DECLARE_FAKE_{kind}({head}{args});')
        defs.append(f'DEFINE_FAKE_{kind}({head}{args});')
    return typedefs, decls, defs, unresolved


CXX_FAKES_H = r'''/* Tracefold fakes for C++ methods and functions the module uses from other files.
 * Every call is recorded. In a test:
 *   tf::calls("Pin::write")             number of calls (short name, or the full signature for one overload)
 *   tf::arg<bool>("Pin::write", 0)      argument 0 of the last call (tf::arg<T>(name, index, call_number) for an earlier one)
 *   tf::returns("Pin::read", 21)        what the fake returns from now on (for a reference result, pass a pointer)
 *   tf::reset()                         forget calls and results (tf_reset_fakes() does this too)
 * Fakes return zero or an empty value until told otherwise. */
#pragma once
#include <any>
#include <map>
#include <string>
#include <type_traits>
#include <utility>
#include <vector>

namespace tf {
struct Call {
    std::string fn;
    std::vector<std::any> args;
    std::vector<long double> nums;
};
struct Result {
    std::any value;
    bool numeric = false;
    long double num = 0;
};
inline std::vector<Call>& history() { static std::vector<Call> h; return h; }
inline std::map<std::string, Result>& results() { static std::map<std::string, Result> r; return r; }
inline std::string short_name(const std::string& s) { auto p = s.find('('); return p == std::string::npos ? s : s.substr(0, p); }
inline bool matches(const std::string& full, const std::string& name) { return full == name || short_name(full) == name; }

template <class T> long double number(const T& v) {
    using D = std::decay_t<T>;
    if constexpr (std::is_arithmetic_v<D> || std::is_enum_v<D>) return static_cast<long double>(v);
    else return 0;
}
template <class T> std::any keep(const T& v) {
    using D = std::decay_t<T>;
    if constexpr (std::is_copy_constructible_v<D> && !std::is_array_v<T>) return std::any(D(v));
    else return std::any();
}
template <class... A> void record(const char* fn, const A&... a) { history().push_back(Call{fn, {keep(a)...}, {number(a)...}}); }
inline void reset() { history().clear(); results().clear(); }

inline int calls(const std::string& name) {
    int n = 0;
    for (auto& c : history()) n += matches(c.fn, name);
    return n;
}
inline const Call* find_call(const std::string& name, int call) {
    const Call* hit = nullptr;
    int k = 0;
    for (auto& c : history())
        if (matches(c.fn, name)) { if (call < 0 || k == call) hit = &c; k++; }
    return hit;
}
template <class T> T arg(const std::string& name, size_t index, int call = -1) {
    const Call* c = find_call(name, call);
    if (!c || index >= c->args.size()) return T{};
    if constexpr (std::is_arithmetic_v<T> || std::is_enum_v<T>) return static_cast<T>(c->nums[index]);
    else if (auto p = std::any_cast<T>(&c->args[index])) return *p;
    return T{};
}
template <class T> void returns(const std::string& name, T value) {
    Result r;
    r.value = std::any(value);
    if constexpr (std::is_arithmetic_v<T> || std::is_enum_v<T>) { r.numeric = true; r.num = static_cast<long double>(value); }
    results()[name] = r;
}
inline const Result* find_result(const std::string& full) {
    auto& r = results();
    auto it = r.find(full);
    if (it == r.end()) it = r.find(short_name(full));
    return it == r.end() ? nullptr : &it->second;
}
template <class B> B& blank() {
    alignas(B) static unsigned char storage[sizeof(B)] = {};
    return *reinterpret_cast<B*>(storage);
}
template <class R> R result(const std::string& full) {
    if constexpr (std::is_void_v<R>) {
        return;
    } else {
        const Result* r = find_result(full);
        if constexpr (std::is_reference_v<R>) {
            using B = std::remove_reference_t<R>;
            if (r) if (auto p = std::any_cast<B*>(&r->value)) return **p;
            return blank<B>();
        } else {
            using D = std::remove_cv_t<R>;
            if (r) {
                if (auto p = std::any_cast<D>(&r->value)) return *p;
                if constexpr (std::is_arithmetic_v<D> || std::is_enum_v<D>) if (r->numeric) return static_cast<D>(r->num);
                if constexpr (std::is_constructible_v<D, const char*>) if (auto p = std::any_cast<const char*>(&r->value)) return D(*p);
            }
            if constexpr (std::is_default_constructible_v<D>) return D{};
            else return blank<D>();
        }
    }
}
}  // namespace tf
'''
CXX_FAKE_LINE = re.compile(r'tf_cxx_fakes\.cpp:(\d+):\d+:')


def split_signature(signature):
    """'Pin::write(bool) const' -> ('Pin', 'write', ['bool'], 'const'). None for what cannot be faked this way."""
    s = re.sub(r'\[abi:[^\]]*\]', '', signature).strip()
    quals = []
    while True:
        for q in (' const', ' volatile', ' &&', ' &'):
            if s.endswith(q):
                quals.insert(0, q.strip())
                s = s[:-len(q)]
                break
        else:
            break
    if not s.endswith(')') or s.startswith(('std::', '__gnu', '{lambda', 'vtable', 'typeinfo')) or '{lambda' in s:
        return None
    depth, i = 0, len(s) - 1
    for i in range(len(s) - 1, -1, -1):
        depth += {')': 1, '(': -1}.get(s[i], 0)
        if depth == 0:
            break
    name, params = s[:i], s[i + 1:-1]
    parts, depth, current = [], 0, ''
    for ch in params:
        depth += {'(': 1, '<': 1, '[': 1, ')': -1, '>': -1, ']': -1}.get(ch, 0)
        if ch == ',' and depth == 0:
            parts.append(current.strip())
            current = ''
        else:
            current += ch
    if current.strip():
        parts.append(current.strip())
    if parts == ['void']:
        parts = []
    variadic = bool(parts) and parts[-1] == '...'
    if variadic:
        parts = parts[:-1]
    if any('...' in p for p in parts):
        return None
    if variadic:
        parts.append('...')
    head_end = name.find('operator')
    head = name if head_end < 0 else name[:head_end]
    cut, depth = -1, 0
    for j, ch in enumerate(head):
        depth += {'<': 1, '>': -1}.get(ch, 0)
        if depth == 0 and head[j:j + 2] == '::':
            cut = j
    scope, member = (name[:cut], name[cut + 2:]) if cut >= 0 else ('', name)
    if '<' in member and not member.startswith('operator'):
        return None
    return scope, member, parts, ' '.join(quals)


def cxx_fake(signature, form):
    """One line of C++ that defines a recording fake for signature; form is 'member' or 'free'."""
    split = split_signature(signature)
    if not split:
        return None
    scope, member, params, quals = split
    if '<' in scope:
        return None
    # printf-style functions: the fixed arguments are recorded, the variable ones are accepted and ignored.
    variadic = bool(params) and params[-1] == '...'
    params = params[:-1] if variadic else params
    label = re.sub(r'\[abi:[^\]]*\]', '', signature).replace('\\', '\\\\').replace('"', '\\"')
    args = ', '.join(f'tf_id<{p}> a{i}' for i, p in enumerate(params))
    args += (', ...' if params else '...') if variadic else ''
    record = f'tf::record("{label}"' + ''.join(f', a{i}' for i in range(len(params))) + ');'
    declvals = ', '.join(f'std::declval<{p}>()' for p in params)
    owner = re.sub(r'<.*>$', '', scope).split('::')[-1] if scope else ''
    full = f'{scope}::{member}' if scope else member
    if member == owner or member.startswith('~'):
        return f'{full}({args}) {{ {record} }}' if form == 'member' else None
    if form == 'member':
        if not scope:
            return None
        cv = 'const ' if 'const' in quals.split() else ''
        ref = '&&' if '&&' in quals.split() else '&'
        call = f'std::declval<{cv}{scope}{ref}>().{member}({declvals})'
    else:
        call = f'{full if scope else "::" + member}({declvals})'
    return f'auto {full}({args}) {quals} -> decltype({call}) {{ {record} return tf::result<decltype({call})>("{label}"); }}'


def module_includes(source):
    lines = []
    for line in Path(source).read_text(errors='replace').splitlines():
        stripped = line.strip()
        if re.match(r'#\s*include\s*[<"][^>"]+\.(h|hpp|hh)[>"]', stripped):
            lines.append(stripped)
    return lines


# ---------------------------------------------------------------- one unit

SUPPORT, SUPPORT_LOCK = {}, threading.Lock()


class Unit:
    cxx_support = False
    unity = None

    def __init__(self, job, spec, index, variant):
        if 'defines' in spec:
            # The module belongs to one of several firmware projects in the folder: its own chip settings and headers.
            job = dict(job, defines=spec['defines'], include_dirs=spec.get('include_dirs', job.get('include_dirs', [])),
                       vendor_include_dirs=spec.get('vendor_include_dirs', job.get('vendor_include_dirs', [])))
        self.spec = spec
        self.job = job = dict(job, _gtest=self.uses_gtest)
        self.root = Path(job['root'])
        self.module = spec['module']
        self.dir = WORK / f'u{index}' / variant
        self.dir.mkdir(parents=True, exist_ok=True)
        if spec.get('declarations'):
            self.declare(spec['declarations'])
        self.variant = variant
        mutation = job.get('mutation')
        if mutation and mutation.get('path') == self.module:
            mutated = self.dir / 'mutated' / Path(self.module).name
            mutated.parent.mkdir(parents=True, exist_ok=True)
            mutated.write_text(mutation['content'])
            self.source = mutated
        else:
            self.source = self.root / self.module
        self.module_dir = (self.root / self.module).parent
        if self.source.suffix == '.ino':
            converted = self.dir / (self.source.stem + '.cpp')
            converted.write_text('#include <Arduino.h>\n' + self.source.read_text(errors='replace'))
            self.source = converted
        self.cxx = is_cxx(self.source) or any(is_cxx(t['path']) for t in spec.get('tests', []))
        self.flags = base_flags(job) + (SAN_FLAGS if variant == 'checked' else []) + (['--coverage'] if job.get('coverage', True) else [])
        self.log = []
        self.companion_objects = []
        self.cxx_objects = []
        self.cxx_methods = []

    def declare(self, text):
        path = self.dir / 'tf_sdk.h'
        path.write_text(text)
        self.job['_sdk'] = str(path)

    def compile(self, source, output, extra=(), calls=None):
        if source == self.source and re.search(r'(?:^|\bint\s+|\bvoid\s+)main\s*\([^;{]*\)\s*(?://[^\n]*|/\*.*?\*/|\s)*\{', Path(source).read_text(errors='replace'), re.M | re.S):
            # The test program has its own main(); the firmware's becomes tf_app_main().
            extra = list(extra) + ['-Dmain=tf_app_main']
        args = compiler(source, self.job) + self.flags + plugin_flags(self.job, calls) + include_flags(self.job, self.module_dir) + list(extra) \
            + ['-c', str(source), '-o', str(output)]
        code, out, _ = sh(args, timeout=180)
        if out.strip():
            self.log.append(f'$ compile {Path(str(source)).name}\n' + out)
        return code == 0, out

    def complete(self, module_obj, rounds=24):
        """Compile the module. Names that the vendor's missing headers would declare are worked out from the code and the
        compiler's messages, round by round, until the file builds or nothing new is learned."""
        calls, known, log = self.dir / 'calls.txt', None, ''
        for _ in range(rounds):
            calls.unlink(missing_ok=True)
            ok, out = self.compile(self.source, module_obj, calls=calls)
            log = log or ('' if ok else out)
            if MISSING_HEADER.search(out):
                break
            if ok and not calls.exists():
                break
            if known is None:
                _, text, _ = sh(compiler(self.source, self.job) + base_flags(self.job) + include_flags(self.job, self.module_dir) + ['-E', '-w', str(self.source)], timeout=120)
                known = Declarations(text, self.job.get('family', 'generic'), not str(self.source).endswith('.c'))
            learned = known.calls(calls.read_text(errors='replace')) if ok else known.absorb(out)
            if not learned:
                break
            self.declare(known.render())
        if known and not ok and self.job.pop('_sdk', None):
            # Guessing did not finish the job: report the compiler's first complaint about the project's own code.
            return ok, log + ('\nAfter declaring the names of the missing header, this remains:\n' + out[:3000] if out != log else ''), None
        return ok, out, known if known and self.job.get('_sdk') else None

    def all_missing_headers(self):
        """Every header the module (and the headers it reaches) includes but nobody has, found in one pass: the compiler
        stops at the first missing header, while -MM -MG lists them all as dependencies and carries on."""
        args = compiler(self.source, self.job) + base_flags(self.job) + include_flags(self.job, self.module_dir) + ['-MM', '-MG', '-w', str(self.source)]
        code, out, _ = sh(args, timeout=120)
        names = set()
        for token in out.replace('\\\n', ' ').split()[1:]:
            if token.endswith(':') or not token.lower().endswith(('.h', '.hpp', '.hh', '.hxx', '.inc')):
                continue
            if not token.startswith('/') and not (self.module_dir / token).exists():
                names.add(token)
        return names

    def direct_includes(self):
        """The module's #include lines that its build really uses. An include inside an #if that is false for this chip or
        board is left out, so the fakes file does not pull in another chip's headers. Found with the preprocessor under the
        module's own settings; if that fails, every #include line is kept."""
        if getattr(self, '_direct_includes', None) is not None:
            return self._direct_includes
        lines = module_includes(self.source)
        args = compiler(self.source, self.job) + base_flags(self.job) + include_flags(self.job, self.module_dir) + ['-E', '-w', str(self.source)]
        code, out, _ = sh(args, timeout=120)
        if code != 0:
            self._direct_includes = lines
            return lines
        main, stack, entered = None, [], []
        for marker in re.finditer(r'^#\s+\d+\s+"([^"]*)"((?:\s+\d)*)\s*$', out, re.M):
            name, flags = marker.group(1), marker.group(2).split()
            if main is None:
                main, stack = name, [name]
            elif '1' in flags:  # entering a header from the file on top of the stack
                if stack and stack[-1] == main:
                    entered.append(name)
                stack.append(name)
            elif '2' in flags:  # returning to an including file
                while len(stack) > 1 and stack[-1] != name:
                    stack.pop()
                stack[-1:] = [name]
            else:
                stack[-1:] = [name]
        used = []
        for line in lines:
            target = re.match(r'#\s*include\s*[<"]([^>"]+)[>"]', line).group(1)
            if any(path == target or path.endswith('/' + target.lstrip('./')) for path in entered):
                used.append(line)
        self._direct_includes = used
        return used

    def share_header_data(self, module_obj, *others):
        """Some headers define variables instead of declaring them; the module, the fakes and the test each get a copy. The
        module's copy is the one that counts: the same names become weak in the other objects."""
        def defined(obj):
            _, text, _ = sh(['nm', '-g', '--defined-only', str(obj)])
            return {line.split()[-1] for line in text.splitlines() if len(line.split()) == 3 and line.split()[1] in 'BDRGS'}
        mine = defined(module_obj)
        if not hasattr(self, '_header_data'):
            self._header_data = mine & defined(others[0])  # the fakes contain nothing of the module except its headers
        for obj in others:
            if self._header_data:
                sh(['objcopy', *[f'--weaken-symbol={n}' for n in sorted(self._header_data)], str(obj)])

    def link(self, objects, output):
        # A C file in an Arduino project still links the C++ core.
        linker = 'g++' if self.cxx or self.cxx_support else 'gcc'
        libs = ['-lgtest', '-lgmock', '-pthread'] if self.uses_gtest else []
        if libs and int(self.job.get('word_size', 64)) == 32:
            libs = ['-L/opt/tracefold/gtest32'] + libs  # GoogleTest built for 32-bit
        # A 32-bit program normally starts at 0x08048000, inside the flash of STM32 chips; move it out of the way.
        place = ['-Wl,-Ttext-segment=0x14000000'] if int(self.job.get('word_size', 64)) == 32 else []
        code, out, _ = sh([linker, *self.flags, '-no-pie', *place, '-o', str(output), *map(str, objects), *libs, '-lm'], timeout=180)
        return code == 0, out

    @property
    def uses_gtest(self):
        return any(GTEST.search(t['content']) for t in self.spec.get('tests', []))

    def support_objects(self):
        """Tracefold's own C files (register memory, Arduino core...) and Unity, built once per set of compiler flags."""
        flags = [f for f in self.flags if f != '--coverage']
        job = {k: v for k, v in self.job.items() if k != '_sdk'}
        key = hashlib.sha1(json.dumps([flags, job.get('defines', []), job.get('cxx_std'), job.get('c_std')]).encode()).hexdigest()[:16]
        with SUPPORT_LOCK:
            if key not in SUPPORT:
                folder = WORK / 'objects' / key
                folder.mkdir(parents=True, exist_ok=True)
                objects = []
                for name in sorted(os.listdir(WORK / 'support')):
                    source, obj = WORK / 'support' / name, folder / (name + '.o')
                    code, out, _ = sh([*compiler(source, job), *flags, *include_flags(job), '-c', str(source), '-o', str(obj)], timeout=180)
                    if code != 0:
                        raise BuildError('Tracefold support code did not compile:\n' + tail(out))
                    objects.append(obj)
                sh(['gcc', *flags, '-I' + str(UNITY), '-DUNITY_INCLUDE_DOUBLE', '-c', str(UNITY / 'unity.c'), '-o', str(folder / 'unity.o')])
                SUPPORT[key] = (objects, folder / 'unity.o')
            objects, self.unity = SUPPORT[key]
        self.cxx_support = any(o.name.endswith(('.cpp.o', '.cc.o')) for o in objects)
        return list(objects)

    def externals(self, module_obj, support):
        """Symbols the module needs from outside itself (other modules, drivers, the SDK)."""
        stub = self.dir / 'tf_probe_main.c'
        stub.write_text('int main(void){return 0;}\n')
        obj = self.dir / 'tf_probe_main.o'
        sh(['gcc', *self.flags, '-c', str(stub), '-o', str(obj)])
        ok, out = self.link([module_obj, obj, *support], self.dir / 'probe')
        names = sorted(set(UNDEFINED.findall(out)))
        return [n for n in names if not n.startswith(LIBRARY_PREFIXES)], out

    def make_fakes(self, externals):
        if self.source.suffix in C_EXT:
            protos = prototypes(self.source, self.job, self.module_dir)
            missing = [n for n in externals if n not in protos]
            if missing:
                protos = {**declared_prototypes(self.source, self.job, self.module_dir, missing), **protos}
        else:
            protos = self.cxx_prototypes()
        functions = [n for n in externals if n in protos]
        others = [n for n in externals if n not in protos]
        variables = extern_variables(self.source, self.job, self.module_dir, others)
        real = self.data_companions(list(variables))
        typedefs, decls, defs, unresolved = fake_declarations(functions, protos)
        unresolved += [n for n in others if n not in variables]
        includes = self.direct_includes()
        (self.dir / 'tf_cxx_fakes.h').write_text(CXX_FAKES_H)
        methods = []
        if self.source.suffix not in C_EXT:
            methods = self.cxx_fakes([n for n in unresolved if '(' in n or re.fullmatch(r'[A-Za-z_]\w*(?:::\w+)+', n)], includes)
            self.cxx_methods = methods
            if methods:
                classes = {split_signature(m)[0] for m in methods if '(' in m and split_signature(m)}
                unresolved = [n for n in unresolved if n not in methods and
                              not (n.startswith(('vtable for ', 'typeinfo for ', 'typeinfo name for ')) and n.split(' for ', 1)[1] in classes)]
        listed = ['/* C++ methods and functions from other files, faked: every call is recorded, results are zero until set.',
                  '   Use tf::calls("Class::method"), tf::arg<T>("Class::method", index), tf::returns("Class::method", value).',
                  *[f'     {m}' for m in methods], '*/'] if methods else []
        header = ['/* Automatic fakes for everything this module calls outside itself. */', '#ifndef TF_FAKES_H', '#define TF_FAKES_H',
                  '#include <stdint.h>', '#include <stddef.h>', *includes, '#include "fff.h"',
                  '#ifdef __cplusplus', '#include "tf_cxx_fakes.h"', '#endif', *listed,
                  '#ifdef __cplusplus', 'extern "C" {', '#endif', *typedefs, *decls]
        # A global variable has the same symbol in C and C++, but its declaration must match the project's own: inside the
        # extern "C" block for a C module, outside it for a C++ module.
        variable_lines = [f'extern {vtype} {name}{suffix};' + (f'  /* real data, linked from {real[name]} */' if name in real else '')
                          for name, (vtype, suffix) in variables.items()]
        cxx_module = self.source.suffix not in C_EXT
        header += ([] if cxx_module else variable_lines) + ['void tf_reset_fakes(void);', '#ifdef __cplusplus', '}', '#endif']
        header += (variable_lines if cxx_module else []) + ['#endif', '']
        (self.dir / 'tf_fakes.h').write_text('\n'.join(header))
        body = ['#include "tf_fakes.h"', 'DEFINE_FFF_GLOBALS;', *defs]
        for name, (vtype, suffix) in variables.items():
            # Weak, so a test that defines the same variable itself (for example a HAL handle) still links.
            if name not in real:
                if cxx_module and re.search(r'\bconst\b', vtype) and not re.search(r'\*\s*$', vtype):
                    # In C++ a const global is private to its file unless it is extern, and it must be given a value.
                    body.append(f'__attribute__((weak)) extern {vtype} {name}{suffix} = {{}};')
                else:
                    body.append(f'__attribute__((weak)) {vtype} {name}{suffix};')
        body.append('void tf_reset_fakes(void) {')
        body += [f'    RESET_FAKE({n});' for n in functions if n not in unresolved]
        body += ['    FFF_RESET_HISTORY();'] + (['    tf::reset();'] if self.source.suffix not in C_EXT else []) + ['}', '']
        fakes_source = self.dir / ('tf_fakes.cpp' if self.source.suffix not in C_EXT else 'tf_fakes.c')
        fakes_source.write_text('\n'.join(body))
        return {'functions': [{'name': n, 'returns': protos[n]['ret'], 'params': protos[n]['params']} for n in functions if n not in unresolved],
                'variables': [{'name': n, 'type': v[0] + v[1], **({'linked_from': real[n]} if n in real else {})} for n, v in variables.items()],
                'methods': methods, 'unresolved': unresolved, 'source': fakes_source}

    def cxx_fakes(self, signatures, includes):
        """Recording fakes for C++ methods and functions defined in other files. Each is tried as a member, then as a free or
        static function; whatever the compiler still rejects is left out (and stays unresolved)."""
        self.cxx_objects = []
        forms = {s: 'member' for s in signatures if '(' not in s or split_signature(s)}
        source = self.dir / 'tf_cxx_fakes.cpp'
        obj = self.dir / 'tf_cxx_fakes.o'
        for _ in range(6):
            lines = ['#include <utility>', *includes, '#include "tf_cxx_fakes.h"', 'template <class T> using tf_id = T;']
            at = {}
            for sig, form in forms.items():
                # A static data member of a class from another file: FOC::id
                code = cxx_fake(sig, form) if '(' in sig else f'__attribute__((weak)) decltype({sig}) {sig}{{}};'
                if code:
                    at[len(lines) + 1] = sig
                    lines.append(code)
            if not at:
                return []
            source.write_text('\n'.join(lines) + '\n')
            ok, out = self.compile(source, obj, ['-I' + str(self.dir)])
            if ok:
                self.cxx_objects = [obj]
                return list(at.values())
            bad = {at[int(n)] for n in CXX_FAKE_LINE.findall(out) if int(n) in at}
            if not bad:
                return []
            for sig in bad:
                if '(' in sig and forms[sig] == 'member' and cxx_fake(sig, 'free'):
                    forms[sig] = 'free'
                else:
                    del forms[sig]
        return []

    def data_companions(self, names):
        """Project files that define data the module uses (fonts, lookup or calibration tables) and contain nothing that
        runs or needs anything else. They are linked as they are, so tests see the real tables instead of zeros."""
        if not names:
            return {}
        wanted = set(names)
        definition = re.compile(r'^(?!\s*extern\b)[^#\n;{}()]*?\b(' + '|'.join(map(re.escape, sorted(wanted))) + r')\b\s*(?:\[[^\]]*\]\s*)*=', re.M)
        found, checked = {}, 0
        for path in sorted(self.root.rglob('*')):
            if not wanted or checked > 3000:
                break
            if path.suffix not in ('.c', '.cpp', '.cc', '.cxx') or path == self.root / self.module or 'tracefold_tests' in path.parts:
                continue
            checked += 1
            try:
                text = path.read_text(errors='replace')
            except OSError:
                continue
            if not definition.search(text):
                continue
            obj = self.dir / ('data_' + re.sub(r'\W', '_', str(path.relative_to(self.root))) + '.o')
            ok, _ = self.compile(path, obj)
            if not ok:
                continue
            _, defined, _ = sh(['nm', '-g', '--defined-only', str(obj)])
            _, undefined, _ = sh(['nm', '-u', str(obj)])
            symbols = [line.split()[-2:] for line in defined.splitlines() if len(line.split()) >= 2]
            runs = [n for kind, n in symbols if kind in 'TW' and not n.startswith(('__', '_GLOBAL_', '_sub_'))]
            needs = [n for n in (line.split()[-1] for line in undefined.splitlines() if line.strip())
                     if not n.startswith(LIBRARY_PREFIXES) and not n.startswith(('__asan', '__ubsan', '__gcov', '__sanitizer', '_GLOBAL_'))]
            provides = {n for _, n in symbols} & wanted
            if runs or needs or not provides:
                continue
            self.companion_objects.append(obj)
            for name in provides:
                found[name] = str(path.relative_to(self.root))
            wanted -= provides
        return found

    def cxx_prototypes(self):
        """C-linkage prototypes for a C++ module, read from the declarations it can see."""
        return declared_prototypes(self.source, self.job, self.module_dir)

    def runner(self, names, cxx):
        lines = ['#include "unity.h"', '#include <string.h>', '#include "tf_fakes.h"',
                 '#ifdef __cplusplus', 'extern "C" {', '#endif',
                 '__attribute__((weak)) void setUp(void) {}', '__attribute__((weak)) void tearDown(void) {}',
                 'void tf_reset_registers(void);']
        # Test functions have the linkage of their own file: C++ names in a C++ test, C names in a C test.
        tests = [f'void {n}(void);' for n in names]
        lines += ([] if cxx else tests) + ['#ifdef __cplusplus', '}', '#endif'] + (tests if cxx else [])
        lines += ['int main(int argc, char **argv) {', '    UnityBegin("tests");']
        for n in names:
            lines.append(f'    if (argc < 2 || strcmp(argv[1], "{n}") == 0) {{ tf_reset_fakes(); tf_reset_registers(); UnityDefaultTestRun({n}, "{n}", 0); }}')
        lines += ['    return UnityEnd();', '}', '']
        path = self.dir / ('tf_runner.cpp' if cxx else 'tf_runner.c')
        path.write_text('\n'.join(lines))
        return path

    def build(self):
        """Compile module, fakes and tests. Returns a report; never raises for project errors."""
        support = self.support_objects()
        module_obj = self.dir / 'module.o'
        ok, out = self.compile(self.source, module_obj)
        if not ok:
            return {'ok': False, 'stage': 'module', 'log': tail(out, 8000), 'missing_headers': sorted(set(MISSING_HEADER.findall(out)))}
        externals, _ = self.externals(module_obj, support)
        fakes = self.make_fakes(externals)
        fakes_obj = self.dir / 'tf_fakes.o'
        ok, out = self.compile(fakes['source'], fakes_obj, ['-I' + str(FFF), '-I' + str(self.dir)])
        if not ok:
            return {'ok': False, 'stage': 'fakes', 'log': tail(out, 8000), 'fakes': fakes_public(fakes)}
        self.share_header_data(module_obj, fakes_obj)
        result = {'ok': True, 'fakes': fakes_public(fakes), 'tests': [], 'binaries': {}}
        for test in self.spec.get('tests', []):
            path = self.dir / 'tests' / test['path']
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(test['content'])
            extra = ['-I' + str(UNITY), '-I' + str(FFF), '-I' + str(self.dir), '-DUNITY_INCLUDE_DOUBLE']
            test_obj = self.dir / (Path(test['path']).name + '.o')
            ok, out = self.compile(path, test_obj, extra)
            if not ok:
                result['tests'].append({'path': test['path'], 'ok': False, 'stage': 'test', 'log': tail(clean_paths(out, self.dir), 8000)})
                continue
            gtest = bool(GTEST.search(test['content']))
            if self._header_data:
                self.share_header_data(module_obj, test_obj)
            objects = [module_obj, fakes_obj, test_obj, *self.companion_objects, *self.cxx_objects, *support]
            if gtest:
                names = ['.'.join(m) for m in GTEST.findall(test['content'])]
            else:
                names = TEST_FN.findall(test['content'])
                runner = self.runner(names, is_cxx(test['path']))
                runner_obj = self.dir / (runner.name + '.o')
                self.compile(runner, runner_obj, ['-I' + str(UNITY), '-I' + str(FFF), '-I' + str(self.dir), '-DUNITY_INCLUDE_DOUBLE'])
                objects += [runner_obj, self.unity]
            if gtest:
                main = self.dir / 'tf_gtest_main.cpp'
                main.write_text('#include <gtest/gtest.h>\n#include "tf_fakes.h"\nextern "C" void tf_reset_registers(void);\n'
                                'class TfReset : public ::testing::EmptyTestEventListener { void OnTestStart(const ::testing::TestInfo&) override '
                                '{ tf_reset_fakes(); tf_reset_registers(); } };\nint main(int argc, char **argv) { ::testing::InitGoogleTest(&argc, argv); '
                                '::testing::UnitTest::GetInstance()->listeners().Append(new TfReset); return RUN_ALL_TESTS(); }\n')
                main_obj = self.dir / 'tf_gtest_main.o'
                self.compile(main, main_obj, ['-I' + str(self.dir), '-I' + str(FFF)])
                objects.append(main_obj)
            binary = self.dir / ('t_' + re.sub(r'\W', '_', test['path']))
            ok, out = self.link(objects, binary)
            if not ok:
                # Data the test itself uses (a font, a lookup table) may live in another project file: link it and retry.
                before = len(self.companion_objects)
                if self.data_companions(sorted(set(UNDEFINED.findall(out)))):
                    objects = objects + self.companion_objects[before:]
                    ok, out = self.link(objects, binary)
            if not ok and self.source.suffix not in C_EXT:
                # C++ methods only the test uses (for example the constructor of a class it passes in) get fakes too.
                wanted = [n for n in sorted(set(UNDEFINED.findall(out))) if ('(' in n or re.fullmatch(r'[A-Za-z_]\w*(?:::\w+)+', n)) and n not in self.cxx_methods]
                if wanted:
                    test_includes = [l for l in module_includes(path) if 'tf_fakes' not in l and 'unity' not in l]
                    methods = self.cxx_fakes(self.cxx_methods + wanted, self.direct_includes() + test_includes)
                    if set(methods) > set(self.cxx_methods):
                        self.cxx_methods = methods
                        objects = [o for o in objects if o.name != 'tf_cxx_fakes.o'] + self.cxx_objects
                        ok, out = self.link(objects, binary)
            if not ok:
                dup = sorted(set(MULTIPLE.findall(out)))
                missing = sorted(set(UNDEFINED.findall(out)))
                result['tests'].append({'path': test['path'], 'ok': False, 'stage': 'link', 'log': tail(clean_paths(out, self.dir), 8000),
                                        'duplicate': dup, 'missing': missing})
                continue
            result['tests'].append({'path': test['path'], 'ok': True, 'names': names, 'gtest': gtest, 'binary': str(binary)})
        return result


class BuildError(Exception):
    pass


def fakes_public(fakes):
    return {k: v for k, v in fakes.items() if k != 'source'}


def clean_paths(text, unit_dir):
    return text.replace(str(unit_dir / 'tests') + '/', '').replace(str(unit_dir) + '/', '')


# ---------------------------------------------------------------- running

MEMORY_KINDS = {
    'stack-buffer-overflow': 'reads or writes past the end of a local array',
    'heap-buffer-overflow': 'reads or writes past the end of allocated memory',
    'global-buffer-overflow': 'reads or writes past the end of a global array or table',
    'stack-buffer-underflow': 'reads or writes before the start of a local array',
    'heap-use-after-free': 'uses memory after it was freed',
    'double-free': 'frees the same memory twice',
    'stack-use-after-return': 'uses a pointer to a local variable after its function returned',
    'stack-use-after-scope': 'uses a local variable after its block ended',
    'use-after-poison': 'uses memory that is no longer valid',
    'SEGV': 'accesses an invalid address (for example a null pointer)',
    'stack-overflow': 'uses more stack than available (endless recursion or a very large local array)',
    'alloc-dealloc-mismatch': 'frees memory with the wrong function',
    'bad-free': 'frees memory that was not allocated',
}


def summarize_sanitizer(output):
    """A memory error in one plain sentence, with the code location that caused it."""
    match = re.search(r'ERROR: AddressSanitizer: ([\w-]+)', output)
    if not match:
        return None
    kind = match.group(1)
    access = re.search(r'^(READ|WRITE) of size (\d+)', output, re.M)
    where = None
    for frame in re.finditer(r'#\d+ 0x[0-9a-f]+ in (\S+) (/\S+?):(\d+)', output):
        function, path, line = frame.groups()
        if '/opt/tracefold/' in path or '/tmp/tf/' in path and '/tests/' not in path:
            continue
        where = f'{function}() at {path.replace("/source/", "")}:{line}'
        break
    text = 'Memory error: the code ' + MEMORY_KINDS.get(kind, kind.replace('-', ' '))
    if access:
        text += f' ({access.group(1).lower()} of {access.group(2)} bytes)'
    if where:
        text += f', in {where}'
    return text + '.'


def run_test(binary, name, gtest, timeout):
    env = dict(os.environ, ASAN_OPTIONS='detect_leaks=0:detect_odr_violation=0:abort_on_error=0:allocator_may_return_null=1:print_summary=1',
               UBSAN_OPTIONS='print_stacktrace=1', GCOV_PREFIX='', HOME='/tmp')
    args = [binary, '--gtest_filter=' + name, '--gtest_color=no'] if gtest else [binary, name]
    code, out, seconds = sh(args, timeout=timeout, env=env, cwd=str(Path(binary).parent))
    result = judge(code, out, seconds, name, gtest, timeout)
    result['_asan_segv'] = 'AddressSanitizer: SEGV' in out
    return result


def judge(code, out, seconds, name, gtest, timeout):
    findings = sorted(set(m.strip() for m in re.findall(r'runtime error: [^\n]+', out)))[:5]
    if code is None:
        return {'status': 'failed', 'seconds': round(seconds, 3), 'findings': findings,
                'detail': f'The test did not finish within {timeout} s. The code is probably waiting forever, for example for a hardware flag '
                          'or a time value that never changes. A test must set that register or fake value first.\n' + tail(out, 1500)}
    memory = summarize_sanitizer(out)
    if gtest:
        if re.search(r'\[\s+OK\s+\]', out) and code == 0:
            return {'status': 'passed', 'seconds': round(seconds, 3), 'findings': findings, 'detail': ''}
        if '[  SKIPPED ]' in out:
            return {'status': 'skipped', 'seconds': round(seconds, 3), 'findings': findings, 'detail': tail(out, 1500)}
        blocks = re.findall(r'^(?:\S*/tests/)?(\S+?:\d+): Failure\n(.*?)(?=^\S+:\d+: Failure|^\[  FAILED  \]|\Z)', out, re.M | re.S)
        failure = '\n'.join(f'line {where.rsplit(":", 1)[1]}: ' + text.strip() for where, text in blocks)
        detail = memory or failure or crash_text(code, out)
        return {'status': 'failed', 'seconds': round(seconds, 3), 'findings': findings, 'detail': tail(detail, 3000), 'memory_error': bool(memory)}
    match = [m for m in UNITY_LINE.finditer(out) if m.group(3) == name]
    if match:
        state, message = match[-1].group(4), (match[-1].group(5) or '').strip()
        if state == 'PASS' and not memory:
            return {'status': 'passed', 'seconds': round(seconds, 3), 'findings': findings, 'detail': ''}
        if state == 'IGNORE':
            return {'status': 'skipped', 'seconds': round(seconds, 3), 'findings': findings, 'detail': message}
        where = f'line {match[-1].group(2)}: ' if match[-1].group(2) != '0' else ''
        return {'status': 'failed', 'seconds': round(seconds, 3), 'findings': findings, 'memory_error': bool(memory),
                'detail': memory or (where + message)}
    return {'status': 'failed', 'seconds': round(seconds, 3), 'findings': findings, 'memory_error': bool(memory),
            'detail': memory or crash_text(code, out)}


def crash_text(code, out):
    if code is not None and code < 0:
        signal_name = {-11: 'a memory access fault (segmentation fault)', -6: 'an abort', -8: 'a math error (division by zero)',
                       -4: 'an illegal instruction', -7: 'a bus error'}.get(code, f'signal {-code}')
        return f'The program crashed with {signal_name} while running this test.\n' + tail(out, 2500)
    if 'SEGV' in out:
        return 'The program crashed with a memory access fault while running this test.\n' + tail(out, 2500)
    return f'The test process ended without a result (exit code {code}).\n' + tail(out, 2500)


def coverage(units, offset=0):
    """Executed and missing lines of the module under test, merged over every build that ran tests."""
    counts = {}
    for unit in units:
        if not (unit.dir / 'module.gcda').exists():
            continue
        code, out, _ = sh(['gcov', '--json-format', '--stdout', 'module.gcda'], cwd=str(unit.dir), timeout=60)
        try:
            data = json.loads(out[out.index('{'):])
        except ValueError:
            continue
        for f in data.get('files', []):
            if Path(f['file']).name != unit.source.name:
                continue
            for line in f.get('lines', []):
                number = line['line_number'] - offset
                if number > 0:
                    counts[number] = counts.get(number, 0) + line.get('count', 0)
    if not counts:
        return None
    executed = sorted(n for n, c in counts.items() if c > 0)
    missing = sorted(n for n, c in counts.items() if c == 0)
    return {'lines_executed': executed, 'lines_missing': missing, 'percent': round(100 * len(executed) / len(counts), 1)}


def run_unit(job, spec, index):
    timeout = int(job.get('test_timeout', 10))
    select = set(spec.get('select') or [])
    variants = ['checked', 'plain'] if job.get('memory_check', True) else ['plain']
    built = {}
    unit = Unit(job, spec, index, variants[0])
    report = unit.build()
    if not report['ok'] and variants[0] == 'checked':
        # Some projects do not build with memory checking; the plain build still runs the tests.
        unit = Unit(job, spec, index, 'plain')
        report = unit.build()
        variants = ['plain']
    built[variants[0]] = (unit, report)
    out = {'module': spec['module'], 'build': {k: v for k, v in report.items() if k not in ('tests', 'binaries')},
           'memory_check': variants[0] == 'checked', 'tests': [], 'collected': [], 'files': []}
    if not report['ok']:
        out['build']['log'] = report.get('log', '')
        return out
    for test in report['tests']:
        info = {k: v for k, v in test.items() if k != 'binary'}
        out['files'].append(info)
        if not test['ok']:
            continue
        for name in test['names']:
            if select and name not in select:
                continue
            test_id = test['path'] + '::' + name
            out['collected'].append(test_id)
            result = run_test(test['binary'], name, test['gtest'], timeout)
            if variants[0] == 'checked' and result['status'] == 'failed' and result.get('_asan_segv'):
                # Memory checking reserves some register addresses (for example the Cortex-M system area);
                # an access fault there is confirmed by repeating the test without memory checking.
                if 'plain' not in built:
                    plain = Unit(job, spec, index, 'plain')
                    built['plain'] = (plain, plain.build())
                plain_unit, plain_report = built['plain']
                binary = next((t.get('binary') for t in plain_report.get('tests', []) if t.get('path') == test['path'] and t.get('ok')), None)
                if binary:
                    result = run_test(binary, name, test['gtest'], timeout)
                    result['memory_check'] = 'not available for this test (it uses processor registers that memory checking reserves)'
            result.pop('_asan_segv', None)
            out['tests'].append({'id': test_id, 'name': name, 'path': test['path'], **result})
    if job.get('coverage', True):
        numbers = chip_numbers(built[variants[0]][0], built[variants[0]][1], {t['id']: t['status'] for t in out['tests']})
        if numbers:
            out['chip_numbers'] = numbers
        out['coverage'] = coverage([u for u, _ in built.values()], 1 if spec['module'].endswith('.ino') else 0)
    return out


CHIP16_C = r'''
#include <stdarg.h>
#include <string.h>
unsigned char tf_sfr[0x100];
const char *tf_last_asm = "";
unsigned long tf_asm_count;
void tf_asm(const char *text) { tf_last_asm = text; tf_asm_count++; }
int tf_asm_value(const char *text, ...) { tf_asm(text); return 0; }
int tf_asm_ran(const char *text) { return (int)tf_asm_count; }
void tf_reset_registers(void) {}
'''


def chip_numbers(unit, report, results):
    """Repeat the passing tests with 2-byte int, as on 8- and 16-bit chips: `seconds * 1000` is right on a PC and wrong there.
    The module, its fakes and the test are built for a 16-bit processor and run in its instruction simulator."""
    if int(unit.job.get('int_bytes', 4)) != 2 or not (CHIP16 / 'msp430-elf-run').exists() or unit.cxx or unit.source.suffix != '.c':
        return None
    job, folder = unit.job, unit.dir / 'chip16'
    folder.mkdir(exist_ok=True)
    flags = ['-mlarge', '-mcpu=msp430x', '-mhwmult=none', '-mcode-region=upper', '-mdata-region=upper', '-ffunction-sections', '-fdata-sections', '-O0', '-g', '-w', '-fno-common',
             '-funsigned-char' if job.get('plain_char') == 'unsigned' else '-fsigned-char', *(['-fshort-enums'] if job.get('short_enums') else []),
             '-std=' + job.get('c_std', 'gnu11'), '-I' + str(UNITY), '-I' + str(FFF), '-I' + str(unit.dir), '-DUNITY_POINTER_WIDTH=32', '-DUNITY_INCLUDE_DOUBLE']
    gcc = str(CHIP16 / 'msp430-elf-gcc')

    def build(source, extra=()):
        obj = folder / (re.sub(r'\W', '_', Path(source).name) + '.o')
        code, out, _ = sh([gcc, *flags, *include_flags(job, unit.module_dir), *extra, '-c', str(source), '-o', str(obj)], timeout=60)
        return obj if code == 0 else None

    support = folder / 'tf_chip16.c'
    support.write_text(CHIP16_C)
    renamed = ['-Dmain=tf_app_main'] if re.search(r'\bmain\s*\(', unit.source.read_text(errors='replace')) else []
    common = [build(unit.source, renamed), build(unit.dir / 'tf_fakes.c'), build(support), build(UNITY / 'unity.c')]
    if None in common:
        return {'checked': 0, 'different': [], 'reason': 'the file does not build for a 16-bit processor'}
    places = ['-Wl,--defsym=tf_low_memory=0', '-Wl,--gc-sections', '-Wl,--allow-multiple-definition']
    places += [f'-Wl,--defsym={n}={a}' if space != 'sfr' else f'-Wl,--defsym={n}=tf_sfr+{a}' for n, (space, a) in (job.get('placed') or {}).items() if re.fullmatch(r'[A-Za-z_]\w*', n)]
    checked, different = 0, []
    for test in report['tests']:
        if not test['ok'] or test['gtest']:
            continue
        obj = build(unit.dir / 'tests' / test['path'])
        names = [n for n in test['names'] if results.get(test['path'] + '::' + n) == 'passed'][:60]
        if not obj:
            continue
        for name in names:
            runner = folder / 'run.c'
            runner.write_text(f'#include "unity.h"\n#include "tf_fakes.h"\n__attribute__((weak)) void setUp(void) {{}}\n__attribute__((weak)) void tearDown(void) {{}}\nvoid {name}(void);\n'
                              f'int main(void) {{ UnityBegin("t"); tf_reset_fakes(); UnityDefaultTestRun({name}, "{name}", 0); return UnityEnd(); }}\n')
            main, binary = build(runner), folder / 'run.elf'
            code, _, _ = sh([gcc, *flags, '-msim', str(main), *map(str, common), str(obj), *places, '-o', str(binary), '-lm'], timeout=60) if main else (1, '', 0)
            if code != 0:
                continue
            code, out, _ = sh([str(CHIP16 / 'msp430-elf-run'), str(binary)], timeout=15)
            match = [m for m in UNITY_LINE.finditer(out) if m.group(3) == name]
            if not match:
                continue
            checked += 1
            if match[-1].group(4) == 'FAIL':
                different.append({'test': test['path'] + '::' + name, 'line': int(match[-1].group(2)), 'detail': (match[-1].group(5) or '').strip()})
    return {'checked': checked, 'different': different}


def probe_unit(job, spec, index):
    """Can the module be built on the host, and what does it need from outside itself?"""
    unit = Unit(job, {**spec, 'tests': []}, index, 'plain')
    unit.flags = base_flags(unit.job)
    support = unit.support_objects()
    module_obj = unit.dir / 'module.o'
    ok, out, known = unit.complete(module_obj)
    if not ok:
        missing = set(MISSING_HEADER.findall(out))
        if missing:
            missing |= unit.all_missing_headers()
        return {'module': spec['module'], 'ok': False, 'log': tail(out, 6000), 'missing_headers': sorted(missing)}
    externals, _ = unit.externals(module_obj, support)
    fakes = unit.make_fakes(externals)
    fakes_obj = unit.dir / 'f.o'
    ok, text = unit.compile(fakes['source'], fakes_obj, ['-I' + str(FFF), '-I' + str(unit.dir)])
    report = {'module': spec['module'], 'ok': ok, 'fakes': fakes_public(fakes), 'fakes_header': (unit.dir / 'tf_fakes.h').read_text(), 'log': '' if ok else tail(text, 4000)}
    if ok:
        # The real question is whether a test can run: link the module with its fakes and an empty test program.
        unit.share_header_data(module_obj, fakes_obj)
        main = unit.dir / 'tf_probe_main.o'
        linked, text = unit.link([module_obj, main, fakes_obj, *unit.companion_objects, *unit.cxx_objects, *support], unit.dir / 'probe')
        if not linked:
            lacking = [n for n in sorted(set(UNDEFINED.findall(text))) if not n.startswith(LIBRARY_PREFIXES)]
            report.update(ok=False, lacking=lacking[:40], log='The file builds, but a test cannot be linked with it: nothing provides ' + ', '.join(lacking[:12]) + '\n' + tail(text, 2500))
    if known:
        report.update(declarations=known.render(), declared=known.summary())
    return report


def mutate(job):
    """Run the tests once per planted bug; a bug is caught if a test that passed now fails or the build breaks.
    Each planted bug builds in its own folder, so several run at the same time (like the build check)."""
    from concurrent.futures import ThreadPoolExecutor
    base_select = job.get('passing') or {}

    def one(index, mutant):
        sub = dict(job, mutation=mutant, memory_check=False, coverage=False)
        spec = next(s for s in job['units'] if s['module'] == mutant['path'])
        spec = dict(spec, select=base_select.get(mutant['path']))
        started = time.monotonic()
        try:
            outcome = run_unit(sub, spec, 1000 + index)
        except BuildError as failure:
            outcome = {'build': {'ok': False, 'log': str(failure)}, 'tests': []}
        caught = (not outcome['build'].get('ok')) or any(t['status'] != 'passed' for t in outcome['tests'])
        shutil.rmtree(WORK / f'u{1000 + index}', ignore_errors=True)
        return {'id': mutant['id'], 'caught': caught, 'seconds': round(time.monotonic() - started, 2)}

    mutants = job.get('mutants', [])
    with ThreadPoolExecutor(max_workers=max(1, int(job.get('workers', 1)))) as pool:
        results = list(pool.map(lambda pair: one(*pair), enumerate(mutants)))
    return {'mutants': results}


def existing(job):
    """The project's own host tests through CMake/CTest, when it defines them."""
    root = Path(job['root'])
    build = WORK / 'existing'
    code, out, _ = sh(['cmake', '-S', str(root), '-B', str(build), '-DCMAKE_BUILD_TYPE=Debug', '-DBUILD_TESTING=ON'], timeout=300)
    if code != 0:
        return {'collected': [], 'tests': [], 'collection_errors': [{'detail': 'The project build could not be configured on the host:\n' + tail(out, 4000)}], 'exit_code': 2}
    code, out, _ = sh(['cmake', '--build', str(build), '-j4'], timeout=900)
    if code != 0:
        return {'collected': [], 'tests': [], 'collection_errors': [{'detail': 'The project did not build on the host:\n' + tail(out, 4000)}], 'exit_code': 2}
    junit = build / 'ctest.xml'
    code, out, _ = sh(['ctest', '--test-dir', str(build), '--output-junit', str(junit), '--timeout', '60'], timeout=1200)
    tests = []
    if junit.exists():
        for m in re.finditer(r'<testcase name="([^"]+)"[^>]*?(?:time="([\d.]+)")?[^>]*?status="(\w+)"[^>]*?(/>|>(.*?)</testcase>)', junit.read_text(errors='replace'), re.S):
            status = {'run': 'passed', 'fail': 'failed', 'notrun': 'skipped', 'disabled': 'skipped'}.get(m.group(3), 'failed')
            tests.append({'id': 'ctest::' + m.group(1), 'status': status, 'origin': 'existing', 'detail': tail(re.sub(r'<[^>]+>', '', m.group(5) or ''), 2000)})
    return {'collected': [t['id'] for t in tests], 'tests': tests, 'collection_errors': [] if tests else [{'detail': 'CTest found no tests.\n' + tail(out, 2000)}],
            'exit_code': 0 if tests and all(t['status'] != 'failed' for t in tests) else (1 if tests else 2)}


GDB_TRACE = r"""
import gdb, json, os
TEST = os.environ['TF_TEST']
FILES = set(os.environ['TF_FILES'].split('|'))
OUT = os.environ['TF_OUT']
LIMIT = int(os.environ.get('TF_STEPS', '3000'))
MODULE = os.environ['TF_MODULE']
GLOBALS = [g for g in os.environ.get('TF_GLOBALS', '').split('|') if g]
gdb.execute('set pagination off')
gdb.execute('set confirm off')
gdb.execute('set print pretty off')
gdb.execute('set print elements 16')
gdb.execute('set width 0')
lines, last = [], None
def local_values(frame):
    values = []
    try:
        block = frame.block()
    except RuntimeError:
        return values
    seen = set()
    current = frame.find_sal().line
    while block is not None and len(values) < 12:
        for symbol in block:
            # A local declared on this line or later holds leftover memory, not a value of the program yet.
            if symbol.is_variable and symbol.line and current and symbol.line >= current:
                continue
            if (symbol.is_variable or symbol.is_argument) and symbol.name not in seen:
                seen.add(symbol.name)
                try:
                    text = str(symbol.value(frame))
                except Exception:
                    continue
                values.append(symbol.name + ' = ' + text[:60].replace('\n', ' '))
        if block.function is not None:
            break
        block = block.superblock
    if os.path.basename(frame.find_sal().symtab.filename) == MODULE:
        for name in GLOBALS:
            try:
                values.append(name + ' = ' + str(gdb.parse_and_eval("'" + MODULE + "'::" + name))[:60].replace('\n', ' '))
            except gdb.error:
                pass
    return values
try:
    gdb.execute('break ' + os.environ['TF_BREAK'], to_string=True)
    gdb.execute('run ' + os.environ['TF_ARGS'], to_string=True)
    start_depth = None
    for _ in range(LIMIT * 3):
        frame = gdb.selected_frame()
        sal = frame.find_sal()
        name = os.path.basename(sal.symtab.filename) if sal.symtab else ''
        depth = 0
        f = frame
        while f is not None:
            depth += 1
            f = f.older()
        if start_depth is None:
            start_depth = depth
        if depth < start_depth:
            break
        if name in FILES:
            key = (name, sal.line, depth)
            if key != last:
                lines.append({'file': name, 'line': sal.line, 'function': frame.name(), 'values': local_values(frame)})
                last = key
            if len(lines) >= LIMIT:
                break
            gdb.execute('step', to_string=True)
        else:
            # Unity, fakes and the C library: run to their end and note what a fake returned.
            called = frame.name() or ''
            before = gdb.history_count()
            gdb.execute('finish', to_string=True)
            if gdb.history_count() > before and called and not called.startswith(('Unity', 'Test', 'tf_', '_')):
                lines.append({'file': '(fake)', 'line': 0, 'function': called, 'values': ['returned ' + str(gdb.history(0))[:60]]})
except gdb.error as failure:
    if 'No frame' not in str(failure) and 'not being run' not in str(failure):
        lines.append({'file': '(trace)', 'line': 0, 'function': '', 'values': ['stopped: ' + str(failure)[:120]]})
with open(OUT, 'w') as handle:
    json.dump(lines, handle)
gdb.execute('kill', to_string=True)
"""


def file_statics(source):
    """Names of the module's file-level static variables, shown in traces because tests cannot see them."""
    text = re.sub(r'/\*.*?\*/|//[^\n]*', '', Path(source).read_text(errors='replace'), flags=re.S)
    names, depth = [], 0
    for line in text.splitlines():
        if depth == 0:
            match = re.match(r'\s*static\s+(?:volatile\s+|const\s+)*[\w\s\*]+?\b(\w+)\s*(?:\[[^\]]*\])?\s*(?:=[^;]*)?;', line)
            if match and '(' not in line.split('=')[0]:
                names += [match.group(1)] + re.findall(r',\s*\**\s*(\w+)\s*(?=[,;=\[])', line.split('=')[0])
        depth += line.count('{') - line.count('}')
    return list(dict.fromkeys(names))[:12]


def trace(job):
    """Line-by-line record of what failing tests really executed, with variable values (for the failure judge)."""
    spec = job['units'][0]
    unit = Unit(dict(job, coverage=False), spec, 0, 'plain')
    unit.flags = base_flags(unit.job) + ['-fno-inline']
    report = unit.build()
    script = WORK / 'trace.py'
    script.write_text(GDB_TRACE)
    traces = {}
    module_name = unit.source.name
    for test in report.get('tests', []):
        if not test.get('ok'):
            continue
        files = module_name + '|' + Path(test['path']).name
        for name in job.get('trace', []):
            if name not in test['names']:
                continue
            out = WORK / ('trace_' + re.sub(r'\W', '_', name) + '.json')
            if test['gtest']:
                suite_name, case = name.split('.', 1)
                breakpoint, args = f'{suite_name}_{case}_Test::TestBody', f'--gtest_filter={name}'
            else:
                breakpoint, args = name, name
            env = dict(os.environ, TF_TEST=name, TF_FILES=files, TF_OUT=str(out), TF_BREAK=breakpoint, TF_ARGS=args, HOME='/tmp',
                       TF_MODULE=module_name, TF_GLOBALS='|'.join(file_statics(unit.source)))
            sh(['gdb', '-q', '-nx', '-batch', '-x', str(script), test['binary']], cwd=str(unit.dir), timeout=150, env=env)
            if out.exists():
                steps = json.loads(out.read_text())
                sources = {}
                for path in (unit.source, unit.dir / 'tests' / test['path']):
                    try:
                        sources[path.name] = path.read_text(errors='replace').splitlines()
                    except OSError:
                        pass
                text = ['Each line shows the variable values right AFTER that line ran.']
                for index, step in enumerate(steps):
                    code = sources.get(step['file'], [])
                    line = code[step['line'] - 1].strip()[:120] if 0 < step['line'] <= len(code) else ''
                    where = f"{step['file']}:{step['line']}" if step['line'] else step['file']
                    if step['line']:
                        # gdb shows values before a line runs, which at a function's first line includes locals that
                        # hold leftover memory; the next stop in the same function shows the real result of this line.
                        after = next((s for s in steps[index + 1:] if s['line']), None)
                        values = after['values'] if after and after['function'] == step['function'] and after['file'] == step['file'] else []
                    else:
                        values = step['values']
                    text.append(f"{where} {step['function']}: {line}" + (' | ' + ', '.join(values) if values else '')[:400])
                traces[test['path'] + '::' + name] = compress_trace(text, steps, len(steps) >= LIMIT_STEPS)
    return {'traces': traces}


LIMIT_STEPS = 3000


def compress_trace(text, steps, cut, head=40, tail=160, budget=14000):
    """Long loops (parsers, buffers) produce thousands of steps; the decision usually happens at the end. Keep the start,
    summarise the middle as line counts and keep the end in full, so the judge sees the lines that decided the result."""
    header, body = text[:1], text[1:]
    if len(body) > head + tail:
        middle = steps[head:len(body) - tail]
        counts = {}
        for step in middle:
            if step['line']:
                key = f"{step['file']}:{step['line']} {step['function']}"
                counts[key] = counts.get(key, 0) + 1
        summary = ', '.join(f'{k} ×{v}' for k, v in sorted(counts.items(), key=lambda kv: -kv[1])[:25])
        body = body[:head] + [f'... {len(middle)} steps skipped here (loop repetitions). Lines run in between: {summary}'] + body[-tail:]
    if cut:
        body.append(f'(trace stopped after {LIMIT_STEPS} steps; the test had not finished yet)')
    result = '\n'.join(header + body)
    if len(result) > budget:
        # Keep the end, where the result is decided.
        result = header[0] + '\n...\n' + result[-(budget - len(header[0]) - 5):]
    return result


def main():
    job = json.loads(Path(sys.argv[2] if len(sys.argv) > 2 else '/control/job.json').read_text())
    marker = sys.argv[1]
    WORK.mkdir(parents=True, exist_ok=True)
    write_shims(job)
    action = job['action']
    try:
        if action == 'probe':
            # Each unit builds in its own folder, so several can build at once.
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=max(1, int(job.get('workers', 1)))) as pool:
                result = {'units': list(pool.map(lambda pair: probe_unit(job, pair[1], pair[0]), enumerate(job['units'])))}
        elif action == 'run':
            # Every module has its own folder and every test its own process, so modules can be built and run side by side.
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=max(1, int(job.get('workers', 1)))) as pool:
                result = {'units': list(pool.map(lambda pair: run_unit(job, pair[1], pair[0]), enumerate(job['units'])))}
        elif action == 'mutate':
            result = mutate(job)
        elif action == 'existing':
            result = existing(job)
        elif action == 'analyze':
            result = analyze(job)
        elif action == 'trace':
            result = trace(job)
        else:
            result = {'error': 'unknown action'}
    except BuildError as failure:
        result = {'error': str(failure)}
    print('\n' + marker + json.dumps(result), flush=True)


# Coding rules that matter for the safety of an appliance, in our own words. The numbers are those of MISRA C:2012, so a person
# can look the rule up; the list helps a review and is not a certificate.
SAFETY_RULES = {
    '13.4': 'A value is assigned inside a condition; a comparison (==) was probably meant.', '16.3': 'A switch case runs on into the next one without a break.',
    '16.4': 'A switch has no default branch, so an unexpected state is ignored instead of handled safely.', '17.2': 'A function calls itself; on a small chip this can use up the stack.',
    '18.8': 'An array has a size known only while running; on a small chip this can use up the stack.', '21.3': 'Memory is taken from the heap while running (malloc/free); it can run out after days of use.',
    '9.1': 'A variable may be read before it has a value.', '2.1': 'Code that can never run.', '17.4': 'A path through the function returns no value.',
}
WAIT = re.compile(r'\bwhile\s*\(((?:[^()]|\((?:[^()]|\([^()]*\))*\))*)\)\s*(?:;|\{\s*(?:;|(?:__NOP|NOP|__nop|_nop_|nop)\s*\(\s*\)\s*;)?\s*\})')


def endless_waits(path):
    """while (!(SR & READY)); waits for hardware with no time limit: a broken sensor or bus then stops the whole appliance."""
    text = re.sub(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"', lambda m: re.sub(r'[^\n]', ' ', m.group()), Path(path).read_text(errors='replace'), flags=re.S)
    for match in WAIT.finditer(text):
        condition = match.group(1)
        # while(1); is a deliberate stop; a counter, a clock or a second condition is a time limit.
        if re.fullmatch(r'[\s(]*(?:1|true|TRUE)[\s)]*', condition) or re.search(r'--|\+\+|&&|time|tick|millis|count|retry|[<>]=?(?![<>])', re.sub(r'<<|>>|->', ' ', condition), re.I):
            continue
        if re.search(r'\}\s*$', text[max(0, match.start() - 40):match.start()]) and re.search(r'\bdo\s*\{[^{}]*\}\s*$', text[:match.start()][-600:]):
            continue  # the end of a do { ... } while (...); loop that does work
        yield text.count('\n', 0, match.start()) + 1, ' '.join(condition.split())[:80]


def safety(files, flags):
    found, per_rule = [], {}
    for path in files:
        for line, condition in endless_waits(path):
            found.append((path, line, 'warning', 'waitsForever', f'Waits for ({condition}) without a time limit. If the hardware never answers, the appliance hangs until the watchdog resets it.'))
    _, out, _ = sh(['cppcheck', '--addon=misra', '--enable=style', '--inline-suppr', '--quiet', '--template={file}|{line}|{severity}|{id}|{message}', *flags, *files], timeout=120)
    for line in out.splitlines():
        match = re.match(r'(.*?)\|(\d+)\|\w+\|misra-c2012-([\d.]+)\|', line)
        if match and match.group(3) in SAFETY_RULES and match.group(1) in files:
            key = (match.group(1), match.group(3))
            per_rule[key] = per_rule.get(key, 0) + 1
            if per_rule[key] <= 3:
                found.append((match.group(1), int(match.group(2)), 'warning', 'MISRA ' + match.group(3), SAFETY_RULES[match.group(3)]))
    return found


def analyze(job):
    """Static analysis of the selected modules: problems found without running the code."""
    root = Path(job['root'])
    files = [str(root / s['module']) for s in job['units']]
    code, out, _ = sh(['cppcheck', '--enable=warning,performance,portability', '--inline-suppr', '--quiet',
                       *(['--platform=avr8'] if int(job.get('int_bytes', 4)) == 2 else ['--platform=unix32'] if int(job.get('word_size', 64)) == 32 else []),
                       '--template={file}|{line}|{severity}|{id}|{message}', *include_flags(job), *files], timeout=300)
    findings = []
    for line in out.splitlines():
        parts = line.split('|', 4)
        if len(parts) == 5 and parts[2] in ('error', 'warning', 'performance', 'portability'):
            findings.append({'path': str(Path(parts[0]).relative_to(root)) if parts[0].startswith(str(root)) else parts[0],
                             'line': int(parts[1]) if parts[1].isdigit() else 0, 'severity': parts[2], 'id': parts[3], 'message': parts[4]})
    for path, line, severity, rule, message in safety(files, include_flags(job)):
        findings.append({'path': str(Path(path).relative_to(root)), 'line': line, 'severity': severity, 'id': rule, 'message': message})
    return {'findings': findings[:200]}


if __name__ == '__main__':
    main()
