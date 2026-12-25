# C/C++ firmware: chips used in home appliances

Date: 2026-12-25 · Provider `c-host` · Toolchain image `tracefold-cpp:3` · Virtual board image `tracefold-board:1`

## What was measured

How many firmware files of a project can be tested on the PC: the file builds on its own with fake hardware **and** a test program links with it. This is stricter than the [earlier report](firmware-open-source-builds-2026-12-16.md), which counted files that build. Projects were taken as published, with the detected settings and nothing added. The company model server was not available, so the quality of AI-written tests is not part of this report; the tests behind it were written by hand.

## New: 22 appliance and small-chip projects

Before this work, chips other than Cortex-M, AVR, Arduino and ESP32 were not supported.

| Project | What it is | Chip family | Files that can be tested |
|---|---|---|---|
| [Airclean_board](https://github.com/TimeseekerKK/Airclean_board) `e64e4db` | Air purifier board | generic | 9 / 10 |
| [c2000-inverter](https://github.com/davefiddes/c2000-inverter) `12f3bad` | Motor inverter (C++) | cortex-m | 34 / 64 |
| [CH32V003_SF_SOLAR_LIGHT](https://github.com/Blakesands/CH32V003_SF_SOLAR_LIGHT) `1bce2b2` | Solar light, RISC-V | riscv | 1 / 1 |
| [Code_LB_1SC_HT66F3195-V1.00](https://github.com/BULEDIE/Code_LB_1SC_HT66F3195-V1.00) `245feba` | Battery charger board, Holtek | holtek | 16 / 16 |
| [Electric-Water-Heater](https://github.com/MarkJosephAttia/Electric-Water-Heater) `9fb1e6b` | Electric water heater | pic | 11 / 11 |
| [fan-controller-pic16f887](https://github.com/dlakmalw/fan-controller-pic16f887) `96d3dec` | Fan controller | pic | 18 / 18 |
| [FreeRTOS-brewbot-rx62n](https://github.com/Zizzle/FreeRTOS-brewbot-rx62n) `cf1b97b` | Brewing machine with FreeRTOS, Renesas RX | rx | 63 / 71 |
| [HCS08](https://github.com/Kreoware/HCS08) `bd859c2` | Small S08 program | s08 | 1 / 1 |
| [hy368-trv-stm8-fw](https://github.com/bartek666666/hy368-trv-stm8-fw) `7de6485` | Radiator thermostat | stm8 | 15 / 16 |
| [msp430-reflow-oven](https://github.com/iwasz/msp430-reflow-oven) `6e5ebeb` | Reflow oven | msp430 | 3 / 5 |
| [MSP430-Thermostat](https://github.com/dpercivalle/MSP430-Thermostat) `1b48ab0` | Thermostat | msp430 | 2 / 2 |
| [msp430-washing-machine](https://github.com/Kevochila/msp430-washing-machine) `18a8471` | Washing machine | msp430 | 3 / 3 |
| [PIC16F18325-thermostat](https://github.com/8bitbumgrapes/PIC16F18325-thermostat) `5c00d1b` | Thermostat | pic | 4 / 4 |
| [pic18-comfort-controller](https://github.com/Alexis-c-d/pic18-comfort-controller) `7bdbf34` | Room comfort controller | pic | 1 / 1 |
| [R5F1026A_LED_Demo](https://github.com/id64564jacklee-design/R5F1026A_LED_Demo) `3c28cf7` | LED board | rl78 | 6 / 6 |
| [R5F10Y47_dcmotor](https://github.com/ak1211/R5F10Y47_dcmotor) `30768c5` | DC motor control | rl78 | 9 / 9 |
| [SN8F5602_Induction_cooker](https://github.com/JVVJV/SN8F5602_Induction_cooker) `df7ba35` | Induction cooker | mcs51 | 14 / 15 |
| [stm8-soldering-station-controller](https://github.com/alsav/stm8-soldering-station-controller) `8e9eb56` | Soldering station | stm8 | 1 / 5 |
| [w1209-firmware](https://github.com/mister-grumbler/w1209-firmware) `f508cbc` | Thermostat W1209 | stm8 | 7 / 7 |
| [Washer_8051](https://github.com/cchagas4/Washer_8051) `f458d46` | Washing machine | mcs51 | 0 / 1 |
| [washing-machine-8051](https://github.com/armaaar/washing-machine-8051) `c1fec74` | Washing machine | mcs51 | 6 / 6 |
| [yogurt-maker](https://github.com/mister-grumbler/yogurt-maker) `28e2717` | Yogurt maker | stm8 | 8 / 8 |
| **Total** | | | **232 / 280 (83%)** |

## The nine projects of the earlier report, measured again

| Project | Before, by the stricter measure | Now |
|---|---|---|
| grbl | 17 | 17 / 17 |
| Adafruit NeoPixel | 2 | 6 / 6 |
| lwrb | 2 | 2 / 2 |
| esp-idf-ssd1306 | 28 | 29 / 38 |
| Zephyr example application | 1 | 1 / 1 |
| mcu-starter-projects | 26 | 27 / 28 |
| crazyflie-firmware | 64 (only the first 80 files were checked) | 185 / 204 |
| zumo-32u4 | 4 | 4 / 6 |
| stm32-usart-uart-dma-rx-tx | 33 | 33 / 33 |
| **Total** | **177 / 335 (53%)** | **304 / 335 (91%)** |

**Correction.** The earlier report gave 181 of 211 files (86%). That was the share of the files that were *checked*: preparation stopped after 80 files of a project without saying so, and crazyflie-firmware has 204. All files are checked now, and any left out for lack of time are counted in the preparation message.

## What makes it work

| Difficulty | Answer |
|---|---|
| Vendor compilers accept their own C (`sbit LED = P1^3;`, `@far @interrupt`, `void t(void) interrupt 1`, `P1.3 = 1;`) | The copy that is built is rewritten to plain C, line for line; the project is never changed |
| Registers below address 0x10000, which a PC program cannot use | A compiler plugin sends them to ordinary memory; memory checking stays on |
| Inline assembly of another processor | Recorded instead of run: `tf_asm_ran("sei")` |
| The vendor's header lives in the IDE, not in the project | Registers, types and functions are declared from how the code uses them. Values of unknown constants are made up, and the header says so |
| Settings in Keil, IAR, STM32CubeIDE, e2 studio, Code Composer, MPLAB X, CS+, STVD, Microchip Studio, Segger project files | Read directly: chip, symbols, header folders, plain `char`, enum size |
| `char` is unsigned on ARM and most small chips and signed on a PC | The build follows the chip's compiler |
| `int` has 2 bytes on 8- and 16-bit chips | Passing tests run again in a 16-bit processor simulator; differences are reported (`minutes * 60 * 1000` overflows) |
| Files written on Windows (`#include "..\\Inc\\Main.h"`) | Slashes and letter case are repaired in the copy |

## Whole program on a virtual board

A finished `.elf` can be started on a simulated chip (Renode 1.16): STM32 F0, F1, F4, F7, G0, H7, L0, L1, L5, WBA; nRF52; SAM D21, D51, E70, 4S; Renesas RA. It was tried with one public STM32F4 image, which started and wrote its messages; other chips in the list were not tried.

## Safety review

Results list waits without a time limit and nine MISRA C:2012 rules in our own words. It helps a review; it is not a certificate, and IEC 60730 tests of the processor, memory and clock still need the real chip.

## Limits

- Numbers are stored low byte first here. STM8, S08 and Keil 8051 store the high byte first, so code that splits numbers through a union gives the other order.
- The 2-byte check covers C files with Unity tests, not C++.
- TI C2000 code is accepted, but its 16-bit `char` is not reproduced, and no C2000 project was measured (the inverter above builds for STM32).
- Not tested: Washer_8051 has errors in its own source; the soldering station needs its chip chosen by hand; other files need libraries that are not in the folder.
