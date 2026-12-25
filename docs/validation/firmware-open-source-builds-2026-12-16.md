# C/C++ firmware: building open-source projects of different kinds on the PC

Date: 2026-12-16 · Provider `c-host` · Toolchain image `tracefold-cpp:2`

> **Corrected on 2026-12-25:** only the first 80 files of a project were checked, and crazyflie-firmware has 204. The totals below are shares of the checked files. See the [new measurement](firmware-appliance-chips-2026-12-25.md).

## What was measured

Before Tracefold can write or run a test for a firmware file, it has to build that file on its own on the PC, with automatic fakes for the hardware. This report measures only that step ("preparation") on nine public firmware projects chosen to be different from each other: chips, build systems, operating systems and folder layouts. Writing and running tests needs the company model server, which was not available on this day, so the quality of AI-written tests is not part of this report (see the [CleverCoffee report](firmware-host-2026-12-09.md) for that).

Each project was cloned as it is on GitHub, without downloading its git submodules, and given to Tracefold as a folder with the detected settings and no manual changes. This is the hard case: real company projects normally have their libraries in place.

## Results

| Project | What it is | Files that build, before | After |
|---|---|---|---|
| [grbl](https://github.com/gnea/grbl) `bfb67f0` | CNC machine controller, AVR (ATmega328P), Makefile | failed to start¹ | **17 / 17** |
| [Adafruit NeoPixel](https://github.com/adafruit/Adafruit_NeoPixel) `3a8bb92` | LED driver library for many chips (AVR, ESP32, ESP8266, RP2040...) | failed to start¹ | **6 / 6** |
| [lwrb](https://github.com/MaJerle/lwrb) `d962f51` | Ring buffer library, plain C | 1 / 2 | **2 / 2** |
| [esp-idf-ssd1306](https://github.com/nopnop2002/esp-idf-ssd1306) `fbf73ef` | Display driver with 29 ESP-IDF demo projects in one folder | 1 / 38 | **28 / 38** |
| [Zephyr example application](https://github.com/zephyrproject-rtos/example-application) `f053836` | Zephyr RTOS application with Kconfig settings | 0 / 1 | **1 / 1** |
| [mcu-starter-projects](https://github.com/ataradov/mcu-starter-projects) `0fec083` | 27 minimal projects for different chips (STM32, SAM, nRF, RP2040, GD32, RISC-V...) | 2 / 28 | **26 / 28** |
| [crazyflie-firmware](https://github.com/bitcraze/crazyflie-firmware) `4be4c30` | Nano drone, STM32F4 with FreeRTOS, Kconfig | 33 / 80 | **64 / 80** |
| [zumo-32u4](https://github.com/pololu/zumo-32u4-arduino-library) `f4dfe05` | Robot library, Arduino on an AVR board (ATmega32U4) | 2 / 6 | **4 / 6** |
| [stm32-usart-uart-dma-rx-tx](https://github.com/MaJerle/stm32-usart-uart-dma-rx-tx) `c242589` | 17 projects for 8 STM32 families (F1, F4, G0, G4, L4, H7, U5, C5), some with FreeRTOS | 0 / 33 | **33 / 33** |
| **Total** | | **39 / 211 (18%)** | **181 / 211 (86%)** |

¹ Docker Desktop was still starting and answered slowly; Tracefold gave up after 6 seconds with an unclear message. It now waits up to 25 seconds and says plainly that Docker Desktop is still starting.

Projects that already built were run again to check that nothing got worse: the STM32 sample (2 / 2), CleverCoffee (11 / 13), lwgps (1 / 1), stm32-ssd1306 (1 / 1) and Bounce2 (1 / 1), all unchanged.

## What was changed to get there

Every change is general (no project-specific rules) and has an automated test in `tests/test_cpp_families.py`.

| Problem found | Change |
|---|---|
| A folder holding several firmware projects (one per board or chip) mixed their chip settings and headers | Each project folder (with its own CubeMX, PlatformIO, Keil, IAR, CubeIDE, CMake or Makefile project) is found, and each file is built with its own project's chip settings and headers; a chip choice made for one project stays in that project |
| An STM32 project chose an ESP32 setup because it had a file named `esp_*.h` | The hardware family is chosen by counting evidence in the code, and a project's own header names do not count as SDK evidence |
| Chip settings kept in CMake variables (`set(symbols_SYMB ...)`) or only in the startup file name (`startup_stm32f103xb.s`) were missed | Both are read |
| Zephyr and ESP-IDF `CONFIG_...` settings were missing | The project's Kconfig files and its `prj.conf` / `sdkconfig` choices become a settings header for every file, as in the real build |
| FreeRTOS, CMSIS-RTOS and ESP-IDF headers were missing (git submodules, or the SDK installed elsewhere) | Built-in replacements: FreeRTOS, CMSIS-RTOS v1/v2, ESP-IDF errors, log, timer, GPIO, I2C, SPI master and version macros; their functions become fakes the tests control |
| A project that contains FreeRTOS picked the wrong one of its dozens of CPU ports (`portmacro.h` for a Cortex-M23 on a Cortex-M4 board) | FreeRTOS keeps the project's own headers and settings but uses a PC port; critical sections and yields become calls that tests can count |
| The CMSIS core header (`core_cm4.h` and others) was missing, so `__IO`, NVIC and SysTick were unknown | Built-in CMSIS-Core with NVIC, SCB, SysTick, CoreDebug and DWT at their real addresses, which tests read and write as memory |
| Newer STM32 families failed on registers the F4 layout does not have (`BRR`, `TDR`, `HSLVR`) or clashed with the project's own device header | The STM32 stand-in covers the registers of all families and defers to the project's device header when it has one |
| Arduino libraries for AVR boards did not know the chip's registers (`DDRB`, `PORTB`, `cli()`) | The board's chip is detected (Uno, Leonardo, Mega, PlatformIO board) and its real register names are used; `__flash` data works |
| The generated fakes file copied every `#include` of a file, also those for other chips inside `#if` | Only the headers the file really uses for this chip are included, as decided by the compiler |
| Several planted-bug checks ran one after another | They run in parallel, like the build checks |

## What still does not build, and why

| Files | Reason | What a company project would do |
|---|---|---|
| crazyflie: 7 | The CMSIS-DSP maths library (`arm_math.h`) is a git submodule that was not downloaded | Keep the library in the project folder, or add its folder under *Library and driver header folders* |
| crazyflie: 1 | ARM assembly written directly in C (`bootloader.c`) | Cannot run on a PC; test it on the simulator or board (step 2.3) |
| crazyflie: 8 | Code generated by the build, other missing submodules (radio, sensors), and ARM half-precision floats (`__fp16`) | Generated files must exist in the folder |
| esp-idf-ssd1306: 10 | A USB component installed by the ESP-IDF component manager (not in the folder) (4), settings that only exist when other menu options are switched on (2), and demos written for a newer ESP-IDF version than the default 5.0 (4) | Keep managed components and the project's `sdkconfig` in the folder; for a newer ESP-IDF add for example `ESP_IDF_VERSION_MINOR=2` under compiler defines |
| mcu-starter-projects: 2 | Registers of the SAM flash controller and a RISC-V control register that no built-in replacement provides | Keep the chip vendor's device headers in the project |
| zumo-32u4: 2 | The separate FastGPIO library is not in the folder | Keep the library in the project folder |

## 32-bit builds

Firmware is now built as 32-bit by default (`int`, `long` and pointers have 4 bytes, as on STM32 and ESP32). A test that a millisecond counter wraps from `0xFFFFFFFF` to `4` passes in 32-bit mode and fails in 64-bit mode, which is the point: overflow bugs show up where they would on the board. Memory checking (AddressSanitizer) works in 32-bit mode too, and register addresses of STM32, ESP32 and the Cortex-M core are available in both modes. Projects prepared before this change keep their 64-bit setting until someone changes it.

## How to repeat

Clone the projects above at the listed commits without submodules, add each folder in Tracefold, and choose *Prepare environment only*. The automated checks are `python -m pytest tests/test_cpp_families.py tests/test_cpp_provider.py` (Docker Desktop must be running).
