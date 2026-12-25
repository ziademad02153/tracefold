# Roadmap

What is finished, what comes next, and how each step is accepted. Dates are not promised; each phase ends when its acceptance checks pass on a real project.

## Phase 1: Python (complete)

| Area | State |
|---|---|
| Run a project's existing pytest tests in an isolated environment | Done |
| AI-written tests per module, self-checked before review (trial run, isolation, crash isolation, repair rounds) | Done |
| Quick / Thorough depth; unchanged files reuse earlier tests | Done |
| Human review and approval, locked by hash | Done |
| Failure analysis: code bug vs. wrong expectation, backed by execution traces | Done |
| Protection score (mutation testing) and automatic strengthening | Done |
| Fix requests to paste into an AI assistant, then re-run the same tests | Done |
| Background jobs with progress, ETA, stop and notifications | Done |
| Trials on open-source projects ([results](validation/open-source-trials-2026-11-30.md)) | Done |

Known limits: the generated-test protection score levels off at about 75% on large modules, and code that talks to hardware drivers on import cannot be tested without simulation. Phase 2 removes the second limit.

## Phase 2: Embedded (in progress)

The company builds home appliances, electronics and robots. Embedded support is delivered in three steps, each usable on its own.

| Step | What it adds | Accepted when |
|---|---|---|
| 2.1 Hardware simulation for Python | Device libraries (NI-DAQ, serial, GPIO, CAN, Modbus) are replaced by recorded or scripted fakes, so control software can be tested without the device | A real company Python control app that imports a hardware driver runs its tests with no device connected, and a seeded control fault is caught |
| 2.2 C / C++ on the host | Firmware logic compiled for the PC: Unity / CMock or GoogleTest, fff for fake hardware registers, gcov coverage, the same review and fix loop | A real firmware module builds on the host, generated tests are reviewed, a seeded fault is caught and a repaired build passes the same tests |
| 2.3 Simulator and lab hardware | Renode / QEMU runs of the real firmware image, then an optional lab worker that flashes, resets and reads a physical board | The same approved suite runs on simulator and on hardware, with the results kept apart |

### Step 2.2 progress: C / C++ on the host

Available for trial in the app. Choose a firmware folder or repository and Tracefold detects it on its own (provider `c-host`).

| Area | State |
|---|---|
| Detection of Cortex-M (STM32 HAL, CMSIS), AVR, Arduino, ESP32 (ESP-IDF) and plain C/C++, decided by the evidence in the code; build defines read from Makefile, CMake (including symbol lists kept in variables), PlatformIO, CubeMX files and the chip's startup file | Done |
| Missing SDK headers: built-in stand-ins for CMSIS-Core (NVIC, SCB, SysTick, DWT), FreeRTOS, CMSIS-RTOS v1/v2, ESP-IDF (errors, log, timer, GPIO, I2C, SPI master) and STM32 HAL; Kconfig settings (Zephyr, ESP-IDF) turned into `CONFIG_...` values | Done |
| A folder with several firmware projects (one per board or chip): each file is built with its own project's chip settings and headers | Done |
| Thorough goes on until it finds nothing new: lines never run, planted mistakes no test notices, rules without a test. The draft lists what is still not tested and why | Done |
| A stopped or interrupted check keeps every finished file and goes on from there | Done |
| `npm run check`: one command that says whether Docker, the ports, the AI server and its models are ready, and writes and runs one real test | Done |
| Arduino libraries and sketches for AVR boards (Uno, Leonardo, Mega...) use the chip's real register names | Done |
| Each firmware file built alone in a network-less Docker container (`tracefold-cpp:3`); every outside function becomes a controllable fake (fff), peripheral registers become ordinary memory | Done |
| Unity for C, GoogleTest for C++; one process per test, memory and undefined-behaviour checking (AddressSanitizer, UBSan), hang detection, gcov line coverage | Done |
| AI-written tests with trial run, build repair, failure judging backed by line-by-line gdb traces, correction against documented rules, removal of tests that stay wrong | Done |
| Protection score: planted mistakes in the firmware (operators, limits, bit masks, removed calls) | Done |
| Static checks (cppcheck) and undefined-behaviour notes shown on the results page | Done |
| Arduino / ESP32 appliance firmware: C++ classes from other files faked with recorded calls, PlatformIO libraries, files in flash, over-the-air updates ([CleverCoffee results](validation/firmware-host-2026-12-09.md)) | Done |
| 32-bit builds (the default for microcontrollers): `int`, `long` and pointers have 4 bytes as on the chip, so time counters wrap around and overflows happen where they do on the board. for chips whose `int` has 2 bytes, passing tests are repeated in a 16-bit simulator | Done |
| Chips of home appliances: STM8, 8051, PIC, RL78, RX, MSP430, S08, Holtek, RISC-V, with their vendors' C and IDE project files ([results](validation/firmware-appliance-chips-2026-12-25.md)) | Done |
| Whole firmware image on a virtual board (Renode), started from the project page | Done for a first start; scripted buttons and sensors are open |
| Safety review: waits without a time limit, selected MISRA C rules | Done |
| Trial builds on open-source firmware of different kinds ([results](validation/firmware-open-source-builds-2026-12-16.md)) | Done |
| Acceptance on a real company firmware module | Open |

## Across all projects: requirements and traceability

| Area | State |
|---|---|
| Upload the system file (Word, PDF, Excel, text); rules with identifiers (REQ-12, SRS-3.1...) are found exactly, other "shall / must / يجب" sentences are suggested | Done |
| A person accepts, edits, rejects or adds each rule; nothing counts before that | Done |
| Traceability: each accepted rule shows the approved tests that name it and whether they passed in the latest run | Done |
| Firmware tests written against the accepted rules; a test that states a rule is never changed to match the code | Built and tried with a stand-in AI server; quality with the company models is open |
| AI reading of free prose and of pictures or scanned pages (OCR model such as DeepSeek-OCR); a proposed rule is refused unless its sentence is in the document | Built and tried with a stand-in AI server; quality with the company models is open |
| Vector drawings and rules shown only as a diagram | Not read; the page is listed so a person can add the rule |

## Phase 3: Team service

Shared deployment for the company: sign-in, per-project permissions, PostgreSQL with migrations, durable workers, HTTPS on an internal address, backup and restore. Until then, Tracefold runs on one computer and its API must not be exposed to the network.

## Rules for every new provider

1. Pick a real pilot project with known build and test commands.
2. Reproduce its existing tests first, keeping their native names and results.
3. Generate, review and approve additions; nothing runs before approval.
4. Show a known defect being caught, then the same approved tests passing after the fix.
5. Check the failure paths: missing tools, build errors, no tests, timeout, interruption.
