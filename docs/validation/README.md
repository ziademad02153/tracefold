# Validation

Measured results from running Tracefold on real projects. Each report states what was run, what was found and what is still open.

| Report | What it shows |
|---|---|
| [Open-source trials](open-source-trials-2026-11-30.md) | humanize and validators: existing tests reproduced, real defects reported, generated-test strength compared with the maintainers' own tests |
| [Draft quality and failure analysis](draft-quality-2026-11-30.md) | End-to-end browser check; effect of execution traces on failure verdicts (0/3 → 6/6, and 6/6 on injected real defects) |
| [C/C++ firmware on the host](firmware-host-2026-12-03.md) | STM32 sample with two planted bugs: both caught, no false failures, protection score 50% → 78% across tuning rounds |
| [C/C++ on an open-source home appliance](firmware-host-2026-12-09.md) | CleverCoffee espresso-machine firmware (ESP32, C++): host preparation from over 10 minutes to about 1, 37 tests with no false failures, 99% coverage, protection score 71%; STM32 sample again 2 of 2 bugs caught |
| [C/C++: chips used in home appliances](firmware-appliance-chips-2026-12-25.md) | 22 appliance and small-chip projects (STM8, 8051, PIC, RL78, RX, MSP430, Holtek...): 232 of 280 files can be tested; the earlier nine projects: 304 of 335; 2-byte int check, virtual board, safety review |
| [C/C++: building open-source firmware of different kinds](firmware-open-source-builds-2026-12-16.md) | Nine public projects (AVR, Arduino, ESP-IDF, Zephyr, STM32 with FreeRTOS, folders with many projects): files that build on the PC from 18% to 86% of the files checked (corrected in the newer report), the general fixes behind it, and what still does not build and why |
| [Model selection](model-selection-2026-11-30.md) | Company server models compared on seeded faults; default choices and the approval gate |

## Repeatable checks

Commands are in the [developer guide](../development.md#verification). Automated checks prove the workflow behaves as designed; they are not a measure of how good AI-written tests are on every project. The reports above cover that.
