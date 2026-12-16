"""Firmware families seen in real projects: ESP-IDF and FreeRTOS stand-ins, Kconfig settings, Arduino on AVR boards,
several firmware projects in one folder, and 32-bit builds. The build tests run in the tracefold-cpp image."""
import shutil
import tempfile
import unittest
from pathlib import Path

from execution_core.contracts import Policy, Snapshot, identity
from providers import cpp_repository
from providers.cpp_repository import (CHostProvider, arduino_avr_chip, detect_defines, detect_family, firmware_roots, inputs_identity,
                                      kconfig_header, walk)
from providers.cpp_standins import rtos_or_sdk
from tests.test_cpp_provider import image_available


def project(files):
    root = Path(tempfile.mkdtemp(prefix='tf-fam-'))
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding='utf-8')
    return root, Snapshot('local/x', 'local', root, 'h-' + root.name, len(files))


class DetectionTests(unittest.TestCase):
    def tearDown(self):
        for folder in getattr(self, 'folders', []):
            shutil.rmtree(folder, ignore_errors=True)

    def make(self, files):
        root, snapshot = project(files)
        self.folders = getattr(self, 'folders', []) + [root]
        return root, snapshot

    def test_family_follows_the_evidence_not_a_project_file_name(self):
        # An STM32 project with its own esp_link.h (a driver for an ESP module) is not an ESP-IDF project.
        texts = ['#include "stm32f4xx_hal.h"\n#include "esp_link.h"\n', '#include "stm32f4xx_hal.h"\n']
        self.assertEqual(detect_family(texts, ['src/esp_link.h', 'src/main.c', 'Drivers/stm32f4xx_hal.h']), 'cortex-m')
        self.assertEqual(detect_family(['#include "esp_log.h"\n#include "driver/gpio.h"\n'], ['main/app.c']), 'esp32')
        self.assertEqual(detect_family(['#include <avr/io.h>\n'], ['main.c']), 'avr')
        self.assertEqual(detect_family(['#include <Arduino.h>\n#include "esp_log.h"\n'], ['src/main.cpp']), 'arduino')
        self.assertEqual(detect_family(['int x;\n'], ['lib.c']), 'generic')

    def test_kconfig_defaults_then_chosen_values(self):
        root, _ = self.make({
            'Kconfig': 'config RETRIES\n\tint "Retries"\n\tdefault 3\nconfig FAN\n\tbool "Fan"\n\tdefault y\nconfig NAME\n\tstring "Name"\n\tdefault "oven"\n'
                       'choice\n\tprompt "Mode"\n\tdefault MODE_ECO\nconfig MODE_ECO\n\tbool "Eco"\nconfig MODE_FAST\n\tbool "Fast"\nendchoice\n'
                       'config LIGHT\n\tbool "Light"\n',
            'prj.conf': 'CONFIG_RETRIES=5\n# CONFIG_FAN is not set\nCONFIG_LIGHT=y\n',
        })
        header = kconfig_header(root, walk(root))
        for line in ('#define CONFIG_RETRIES 5', '#define CONFIG_NAME "oven"', '#define CONFIG_MODE_ECO 1', '#define CONFIG_LIGHT 1'):
            self.assertIn(line, header)
        self.assertNotIn('CONFIG_FAN', header)
        self.assertNotIn('CONFIG_MODE_FAST', header)
        plain, _ = self.make({'src/a.c': 'int a;\n'})
        self.assertIsNone(kconfig_header(plain, walk(plain)))

    def test_arduino_boards_with_avr_chips(self):
        leonardo, _ = self.make({'platformio.ini': '[env:x]\nplatform = atmelavr\nboard = leonardo\n', 'src/main.cpp': '#include <Arduino.h>\n'})
        self.assertEqual(arduino_avr_chip(leonardo, walk(leonardo)), '__AVR_ATmega32U4__')
        esp, _ = self.make({'platformio.ini': '[env:x]\nplatform = espressif32\nboard = esp32dev\n', 'src/main.cpp': '#include <avr/io.h>\n'})
        self.assertIsNone(arduino_avr_chip(esp, walk(esp)))
        portable, _ = self.make({'library.properties': 'name=X\narchitectures=*\n', 'src/x.cpp': '#if defined(__AVR_ATmega328P__)\n#endif\n'})
        self.assertIsNone(arduino_avr_chip(portable, walk(portable)))
        avr_library, _ = self.make({'library.properties': 'name=X\narchitectures=avr\n', 'src/x.cpp': '#include <Arduino.h>\n'})
        self.assertEqual(arduino_avr_chip(avr_library, walk(avr_library)), '__AVR_ATmega328P__')

    def test_defines_from_makefiles_cmake_variables_and_startup_files(self):
        root, _ = self.make({
            'Makefile': 'ARCH_CFLAGS += -DSTM32F4XX -DHSE_VALUE=8000000\nCFLAGS += $(ARCH_CFLAGS) -I$(INC)\n',
            'CMakeLists.txt': 'project(app)\nset(symbols_SYMB\n  "USE_FULL_LL_DRIVER"\n  "STM32F103xB"\n)\n',
            'startup/startup_stm32f103xb.s': '',
            'src/main.c': '#include "stm32f1xx.h"\n',
        })
        defines = detect_defines(root, walk(root), 'cortex-m')
        for expected in ('STM32F4XX', 'HSE_VALUE=8000000', 'USE_FULL_LL_DRIVER', 'STM32F103xB'):
            self.assertIn(expected, defines)
        only_startup, _ = self.make({'startup_stm32g071xx.s': '', 'main.c': ''})
        self.assertEqual(cpp_repository.device_define(only_startup, walk(only_startup), None), 'STM32G071xx')

    def test_several_firmware_projects_in_one_folder_keep_their_own_settings(self):
        root, snapshot = self.make({
            'projects/washer/CMakeLists.txt': 'project(washer)\nset(symbols_SYMB "STM32F103xB")\n',
            'projects/washer/inc/board.h': '#define BOARD 1\n',
            'projects/washer/src/main.c': 'int main(void){return 0;}\n',
            'projects/dryer/CMakeLists.txt': 'project(dryer)\nset(symbols_SYMB "STM32G071xx")\n',
            'projects/dryer/inc/board.h': '#define BOARD 2\n',
            'projects/dryer/src/main.c': 'int main(void){return 0;}\n',
            'drivers/common/inc/ring.h': 'int ring(void);\n',
            'drivers/common/src/ring.c': 'int ring(void){return 1;}\n',
        })
        self.assertEqual(firmware_roots(root, walk(root)), ['projects/dryer', 'projects/washer'])
        provider = CHostProvider()
        config = provider.validate(snapshot, provider.discover(snapshot, '.')['recommended_config'])
        settings = provider._root_settings(root, config)
        self.assertIn('STM32F103xB', settings['projects/washer']['defines'])
        self.assertNotIn('STM32G071xx', settings['projects/washer']['defines'])
        self.assertIn('projects/washer/inc', settings['projects/washer']['include_dirs'])
        self.assertNotIn('projects/dryer/inc', settings['projects/washer']['include_dirs'])
        job = provider._job(config, {'manifest': {'firmware_roots': settings, 'extra_defines': ['X']}}, 'probe',
                            units=[{'module': 'projects/dryer/src/main.c'}, {'module': 'drivers/common/src/ring.c'}])
        self.assertEqual(job['units'][0]['defines'], settings['projects/dryer']['defines'] + ['X'])
        self.assertNotIn('defines', job['units'][1])  # shared code keeps the folder-wide settings

    def test_rtos_and_sdk_standins_are_chosen_by_name(self):
        self.assertIn('tf_freertos.h', rtos_or_sdk('freertos/task.h', 'esp32'))
        self.assertIn('tf_freertos.h', rtos_or_sdk('FreeRTOS.h', 'cortex-m'))
        self.assertIsNone(rtos_or_sdk('task.h', 'generic'))  # a project's own task.h without FreeRTOS
        self.assertIn('tf_cmsis_os.h', rtos_or_sdk('cmsis_os2.h', 'cortex-m'))
        self.assertIn('esp_err_t', rtos_or_sdk('esp_err.h', 'esp32'))
        self.assertIn('gpio_set_level', rtos_or_sdk('driver/gpio.h', 'esp32'))
        self.assertIsNone(rtos_or_sdk('driver/gpio.h', 'cortex-m'))

    def test_environments_prepared_before_the_word_size_setting_stay_valid(self):
        old = {'component_root': '.', 'family': 'generic', 'defines': []}
        self.assertEqual(inputs_identity({**old, 'word_size': 64}), identity(old))
        self.assertNotEqual(inputs_identity({**old, 'word_size': 32}), identity(old))


@unittest.skipUnless(image_available(), 'Docker image for C/C++ is not available')
class FamilyBuildTests(unittest.TestCase):
    """Real builds in the toolchain image."""

    def config(self, family, **extra):
        return {'component_root': '.', 'family': family, 'c_std': 'gnu11', 'cxx_std': 'gnu++17', 'include_dirs': ['main', 'src', 'inc'],
                'vendor_include_dirs': [], 'defines': [], 'test_timeout': 5, 'memory_check': True, **extra}

    def test_esp_idf_module_with_freertos_queue_and_kconfig(self):
        root, snapshot = project({
            'main/Kconfig.projbuild': 'menu "Oven"\nconfig OVEN_MAX_C\n\tint "Max"\n\tdefault 250\nendmenu\n',
            'sdkconfig.defaults': 'CONFIG_OVEN_MAX_C=230\n',
            'main/oven.c': '#include "freertos/FreeRTOS.h"\n#include "freertos/queue.h"\n#include "esp_log.h"\n#include "driver/gpio.h"\n'
                           'static const char *TAG = "oven";\n'
                           'int oven_step(QueueHandle_t q) {\n  int target;\n  if (xQueueReceive(q, &target, pdMS_TO_TICKS(100)) != pdTRUE) return -1;\n'
                           '  if (target > CONFIG_OVEN_MAX_C) target = CONFIG_OVEN_MAX_C;\n  ESP_LOGI(TAG, "target %d", target);\n'
                           '  gpio_set_level(GPIO_NUM_5, target > 0);\n  return target;\n}\n',
        })
        try:
            provider = CHostProvider()
            discovered = provider.discover(snapshot, '.')
            self.assertEqual(discovered['family'], 'esp32')
            self.assertEqual(discovered['recommended_config']['word_size'], 32)
            config = provider.validate(snapshot, discovered['recommended_config'])
            environment = provider.prepare(snapshot, config, Policy(prepare_seconds=300))
            self.assertTrue(environment['manifest']['modules']['main/oven.c']['ok'], environment['manifest']['modules'])
            test = ('/* tracefold-module: main/oven.c */\n#include "unity.h"\n#include "freertos/FreeRTOS.h"\n#include "tf_fakes.h"\n'
                    'int oven_step(QueueHandle_t q);\nstatic int wanted;\n'
                    'static BaseType_t give(QueueHandle_t q, void *out, TickType_t t) { *(int *)out = wanted; return pdTRUE; }\n'
                    'void setUp(void) { tf_reset_fakes(); }\nvoid tearDown(void) {}\n'
                    'void test_target_is_capped(void) { wanted = 300; xQueueReceive_fake.custom_fake = give;\n'
                    '  TEST_ASSERT_EQUAL(230, oven_step(0)); TEST_ASSERT_EQUAL(5, gpio_set_level_fake.arg0_val); }\n'
                    'void test_empty_queue(void) { xQueueReceive_fake.return_val = pdFALSE; TEST_ASSERT_EQUAL(-1, oven_step(0)); }\n'
                    'void test_overrun_is_caught(void) { char b[4]; volatile int i = 4; b[i] = 1; TEST_ASSERT_TRUE(1); }\n')
            job = provider._job(config, environment, 'run', units=[{'module': 'main/oven.c', 'tests': [{'path': 't/test_oven.c', 'content': test}]}])
            unit = provider._run(snapshot, job, seconds=300)['units'][0]
            self.assertEqual({t['name']: t['status'] for t in unit['tests']},
                             {'test_target_is_capped': 'passed', 'test_empty_queue': 'passed', 'test_overrun_is_caught': 'failed'}, str(unit)[:3000])
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_arduino_library_on_an_avr_board_uses_registers(self):
        root, snapshot = project({
            'library.properties': 'name=Buzzer\narchitectures=avr\n',
            'src/Buzzer.h': '#pragma once\n#include <Arduino.h>\nclass Buzzer { public: void on(); void off(); };\n',
            'src/Buzzer.cpp': '#include "Buzzer.h"\nvoid Buzzer::on() { cli(); DDRB |= _BV(5); PORTB |= _BV(5); sei(); }\n'
                              'void Buzzer::off() { PORTB &= ~_BV(5); }\n',
        })
        try:
            provider = CHostProvider()
            discovered = provider.discover(snapshot, '.')
            self.assertIn('__AVR_ATmega328P__', discovered['recommended_config']['defines'])
            config = provider.validate(snapshot, {**discovered['recommended_config'], 'word_size': 64})
            test = ('/* tracefold-module: src/Buzzer.cpp */\n#include "unity.h"\n#include "Buzzer.h"\n#include "tf_fakes.h"\n'
                    'void setUp(void) { PORTB = 0; DDRB = 0; }\nvoid tearDown(void) {}\n'
                    'void test_on_drives_pin_5(void) { Buzzer b; b.on(); TEST_ASSERT_EQUAL_HEX8(0x20, PORTB); TEST_ASSERT_EQUAL_HEX8(0x20, DDRB); }\n'
                    'void test_off(void) { Buzzer b; b.on(); b.off(); TEST_ASSERT_EQUAL_HEX8(0, PORTB); }\n')
            job = provider._job(config, {}, 'run', units=[{'module': 'src/Buzzer.cpp', 'tests': [{'path': 't/test_buzzer.cpp', 'content': test}]}])
            unit = provider._run(snapshot, job, seconds=300)['units'][0]
            self.assertEqual({t['name']: t['status'] for t in unit['tests']}, {'test_on_drives_pin_5': 'passed', 'test_off': 'passed'},
                             str(unit)[:3000])
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_headers_of_other_chips_are_not_pulled_into_the_fakes(self):
        # A driver file with a branch per chip: only the branch for this build is included, also in the generated fakes.
        root, snapshot = project({
            'src/led.c': '#include <stdint.h>\n#if defined(OTHER_CHIP)\n#include "other_chip_hal.h"\n#else\n#include "board.h"\n#endif\n'
                         'int led_toggle(void) { return board_write(!board_read()); }\n',
            'inc/board.h': 'int board_read(void);\nint board_write(int level);\n',
        })
        test = ('/* tracefold-module: src/led.c */\n#include "unity.h"\n#include "board.h"\n#include "tf_fakes.h"\nint led_toggle(void);\n'
                'void setUp(void) { tf_reset_fakes(); }\nvoid tearDown(void) {}\n'
                'void test_toggles(void) { board_read_fake.return_val = 1; led_toggle(); TEST_ASSERT_EQUAL(0, board_write_fake.arg0_val); }\n')
        try:
            provider = CHostProvider()
            job = provider._job(self.config('generic'), {}, 'run', units=[{'module': 'src/led.c', 'tests': [{'path': 't/test_led.c', 'content': test}]}])
            unit = provider._run(snapshot, job, seconds=300)['units'][0]
            self.assertEqual({t['name']: t['status'] for t in unit['tests']}, {'test_toggles': 'passed'}, str(unit)[:3000])
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_missing_cmsis_core_uses_the_stand_in_system_registers(self):
        # The device header is in the project; the CMSIS core it includes (a git submodule) is not.
        root, snapshot = project({
            'inc/stm32f4xx.h': '#pragma once\n#include <stdint.h>\ntypedef enum { SysTick_IRQn = -1, USART1_IRQn = 37 } IRQn_Type;\n'
                               '#define __NVIC_PRIO_BITS 4\n#include "core_cm4.h"\n'
                               'typedef struct { __IO uint32_t SR; __IO uint32_t DR; } USART_TypeDef;\n#define USART1 ((USART_TypeDef *)0x40011000UL)\n',
            'src/uart.c': '#include "stm32f4xx.h"\nvoid uart_start(void) { NVIC_SetPriority(USART1_IRQn, 5); NVIC_EnableIRQ(USART1_IRQn); SysTick_Config(168000); }\n'
                          'int uart_in_interrupt(void) { return (SCB->ICSR & SCB_ICSR_VECTACTIVE_Msk) != 0; }\n',
        })
        test = ('/* tracefold-module: src/uart.c */\n#include "unity.h"\n#include "stm32f4xx.h"\nvoid uart_start(void); int uart_in_interrupt(void);\n'
                'void setUp(void) {}\nvoid tearDown(void) {}\n'
                'void test_interrupt_enabled_with_priority(void) { uart_start(); TEST_ASSERT_EQUAL(5, NVIC_GetPriority(USART1_IRQn));\n'
                '  TEST_ASSERT_EQUAL(1, NVIC_GetEnableIRQ(USART1_IRQn)); TEST_ASSERT_EQUAL(167999, SysTick->LOAD); }\n'
                'void test_inside_an_interrupt(void) { SCB->ICSR = 53; TEST_ASSERT_TRUE(uart_in_interrupt()); }\n')
        try:
            provider = CHostProvider()
            for word_size in (32, 64):
                config = provider.validate(snapshot, {**provider.discover(snapshot, '.')['recommended_config'], 'word_size': word_size})
                self.assertEqual(config['family'], 'cortex-m')
                environment = provider.prepare(snapshot, config, Policy(prepare_seconds=300))
                self.assertTrue(environment['manifest']['modules']['src/uart.c']['ok'], environment['manifest']['modules'])
                job = provider._job(config, environment, 'run', units=[{'module': 'src/uart.c', 'tests': [{'path': 't/test_uart.c', 'content': test}]}])
                unit = provider._run(snapshot, job, seconds=300)['units'][0]
                self.assertEqual({t['name']: t['status'] for t in unit['tests']},
                                 {'test_interrupt_enabled_with_priority': 'passed', 'test_inside_an_interrupt': 'passed'}, f'{word_size}-bit: ' + str(unit)[:3000])
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_vendored_freertos_uses_the_host_port_whatever_folder_comes_first(self):
        root, snapshot = project({
            'rtos/include/FreeRTOS.h': '#pragma once\n#include "FreeRTOSConfig.h"\n#include "portmacro.h"\n'
                                       'BaseType_t xTaskResumeAll(void);\nvoid vTaskSuspendAll(void);\n',
            'rtos/portable/GCC/ARM_CM23/portmacro.h': '#error configENABLE_FPU must be defined in FreeRTOSConfig.h\n',
            'rtos/portable/GCC/ARM_CM4F/portmacro.h': '#pragma once\n__asm volatile ("cpsid i");\n',
            'app/inc/FreeRTOSConfig.h': '#pragma once\n#define configTICK_RATE_HZ 1000\n',
            'app/src/counter.c': '#include "stm32f4xx.h"\n#include "FreeRTOS.h"\nstatic volatile uint32_t count;\n'
                                 'uint32_t counter_take(void) { uint32_t now; portENTER_CRITICAL(); now = count; count = 0; portEXIT_CRITICAL(); return now; }\n'
                                 'void counter_isr(void) { count++; }\n',
        })
        test = ('/* tracefold-module: app/src/counter.c */\n#include "unity.h"\n#include "FreeRTOS.h"\n#include "tf_fakes.h"\n'
                'uint32_t counter_take(void); void counter_isr(void);\nvoid setUp(void) { tf_reset_fakes(); }\nvoid tearDown(void) {}\n'
                'void test_taken_inside_a_critical_section(void) { counter_isr(); counter_isr(); TEST_ASSERT_EQUAL(2, counter_take());\n'
                '  TEST_ASSERT_EQUAL(1, vPortEnterCritical_fake.call_count); TEST_ASSERT_EQUAL(1, vPortExitCritical_fake.call_count);\n'
                '  TEST_ASSERT_EQUAL(0, counter_take()); }\n')
        try:
            provider = CHostProvider()
            config = provider.validate(snapshot, {**provider.discover(snapshot, '.')['recommended_config'], 'family': 'cortex-m',
                                                  'include_dirs': ['rtos/portable/GCC/ARM_CM23', 'rtos/portable/GCC/ARM_CM4F', 'rtos/include', 'app/inc']})
            environment = provider.prepare(snapshot, config, Policy(prepare_seconds=300))
            self.assertTrue(environment['manifest']['modules']['app/src/counter.c']['ok'], environment['manifest']['modules'])
            self.assertIn('PC port', environment['log'])
            job = provider._job(config, environment, 'run', units=[{'module': 'app/src/counter.c', 'tests': [{'path': 't/test_counter.c', 'content': test}]}])
            unit = provider._run(snapshot, job, seconds=300)['units'][0]
            self.assertEqual({t['name']: t['status'] for t in unit['tests']}, {'test_taken_inside_a_critical_section': 'passed'}, str(unit)[:3000])
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_project_device_header_with_the_hal_missing(self):
        # The project has the STM32G4 device header (its own register layout, DMA channels) but not the HAL.
        root, snapshot = project({
            'cmsis/stm32g4xx.h': '#pragma once\n#include <stdint.h>\n#define PERIPH_BASE 0x40000000UL\n'
                                 'typedef enum { SysTick_IRQn = -1, DMA1_Channel1_IRQn = 11 } IRQn_Type;\n#define __NVIC_PRIO_BITS 4\n#include "core_cm4.h"\n'
                                 'typedef struct { __IO uint32_t MODER, OTYPER, OSPEEDR, PUPDR, IDR, ODR, BSRR, LCKR, AFR[2], BRR; } GPIO_TypeDef;\n'
                                 'typedef struct { __IO uint32_t CCR, CNDTR, CPAR, CMAR; } DMA_Channel_TypeDef;\n'
                                 'typedef struct { __IO uint32_t CR1, ISR, TDR; } USART_TypeDef;\ntypedef struct { __IO uint32_t CR1, ISR; } I2C_TypeDef;\n'
                                 'typedef struct { __IO uint32_t CR1, SR; } SPI_TypeDef;\ntypedef struct { __IO uint32_t ISR, CR; } ADC_TypeDef;\n'
                                 'typedef struct { __IO uint32_t CR1, CNT; } TIM_TypeDef;\ntypedef struct { __IO uint32_t KR; } IWDG_TypeDef;\n'
                                 'typedef enum { RESET = 0, SET = !RESET } FlagStatus, ITStatus;\n'
                                 '#define GPIOA ((GPIO_TypeDef *)(PERIPH_BASE + 0x08000000UL))\n#define DMA1_Channel1 ((DMA_Channel_TypeDef *)(PERIPH_BASE + 0x20008UL))\n'
                                 '#if defined(USE_HAL_DRIVER)\n#include "stm32g4xx_hal.h"\n#endif\n',
            'src/pump.c': '#include "stm32g4xx.h"\nDMA_HandleTypeDef hdma;\n'
                          'void pump_off(void) { GPIOA->BRR = 1u << 5; hdma.Instance = DMA1_Channel1; HAL_DMA_Abort(&hdma); NVIC_DisableIRQ(DMA1_Channel1_IRQn); }\n',
        })
        test = ('/* tracefold-module: src/pump.c */\n#include "unity.h"\n#include "stm32g4xx.h"\n#include "tf_fakes.h"\nvoid pump_off(void);\n'
                'extern DMA_HandleTypeDef hdma;\nvoid setUp(void) { tf_reset_fakes(); }\nvoid tearDown(void) {}\n'
                'void test_pump_off(void) { pump_off(); TEST_ASSERT_EQUAL_HEX32(1u << 5, GPIOA->BRR); TEST_ASSERT_EQUAL(1, HAL_DMA_Abort_fake.call_count);\n'
                '  TEST_ASSERT_EQUAL_PTR(DMA1_Channel1, hdma.Instance); TEST_ASSERT_EQUAL_HEX32(1u << 11, NVIC->ICER[0]); }\n')
        try:
            provider = CHostProvider()
            config = provider.validate(snapshot, {**provider.discover(snapshot, '.')['recommended_config'], 'family': 'cortex-m',
                                                  'defines': ['USE_HAL_DRIVER', 'STM32G474xx'], 'include_dirs': ['cmsis']})
            environment = provider.prepare(snapshot, config, Policy(prepare_seconds=300))
            self.assertTrue(environment['manifest']['modules']['src/pump.c']['ok'], environment['manifest']['modules'])
            job = provider._job(config, environment, 'run', units=[{'module': 'src/pump.c', 'tests': [{'path': 't/test_pump.c', 'content': test}]}])
            unit = provider._run(snapshot, job, seconds=300)['units'][0]
            self.assertEqual({t['name']: t['status'] for t in unit['tests']}, {'test_pump_off': 'passed'}, str(unit)[:3000])
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_32_bit_builds_match_the_chip(self):
        root, snapshot = project({
            'src/uptime.c': '#include <stdint.h>\nunsigned long uptime_add(unsigned long now, unsigned long step) { return now + step; }\n'
                            'int pointer_size(void) { return (int)sizeof(void *); }\n',
        })
        test = ('/* tracefold-module: src/uptime.c */\n#include "unity.h"\nunsigned long uptime_add(unsigned long, unsigned long);\nint pointer_size(void);\n'
                'void setUp(void) {}\nvoid tearDown(void) {}\n'
                'void test_wraps_after_49_days(void) { TEST_ASSERT_TRUE(uptime_add(0xFFFFFFFFul, 5u) == 4ul); }\n'
                'void test_pointers_have_4_bytes(void) { TEST_ASSERT_EQUAL(4, pointer_size()); }\n')
        try:
            provider = CHostProvider()
            for word_size, expected in ((32, 'passed'), (64, 'failed')):
                job = provider._job(self.config('generic', word_size=word_size), {}, 'run',
                                    units=[{'module': 'src/uptime.c', 'tests': [{'path': 't/test_uptime.c', 'content': test}]}])
                unit = provider._run(snapshot, job, seconds=300)['units'][0]
                self.assertEqual({t['status'] for t in unit['tests']}, {expected}, f'{word_size}-bit: ' + str(unit)[:2000])
        finally:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
