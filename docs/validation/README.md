# Validation

Measured results from running Tracefold on real projects. Each report states what was run, what was found and what is still open.

| Report | What it shows |
|---|---|
| [Open-source trials](open-source-trials-2026-11-30.md) | humanize and validators: existing tests reproduced, real defects reported, generated-test strength compared with the maintainers' own tests |
| [Draft quality and failure analysis](draft-quality-2026-11-30.md) | End-to-end browser check; effect of execution traces on failure verdicts (0/3 → 6/6, and 6/6 on injected real defects) |
| [C/C++ firmware on the host](firmware-host-2026-12-03.md) | STM32 sample with two planted bugs: both caught, no false failures, protection score 50% → 78% across tuning rounds |
| [Model selection](model-selection-2026-11-30.md) | Company server models compared on seeded faults; default choices and the approval gate |

## Repeatable checks

Commands are in the [developer guide](../development.md#verification). Automated checks prove the workflow behaves as designed; they are not a measure of how good AI-written tests are on every project. The reports above cover that.
