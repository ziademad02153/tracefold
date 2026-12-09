# C/C++ firmware on the host: first quality measurements

Date: 2026-12-03 · Provider `c-host` · Depth: Quick · Test-writing model `qwen3-coder:30b`, judge `qwen3.5:35b-a3b`

## What was run

A small STM32F4 project (HAL, CMSIS, CubeMX-style layout, Makefile) with two firmware files and two known bugs planted in them:

| File | Documented rule | Planted bug |
|---|---|---|
| `thermostat.c` (ADC reading, heater relay, door switch, sensor fault latch) | "at or above (target + 2 C) the heater turns off" | Uses `>` instead of `>=`, so the heater stays on at exactly target + 2 |
| `uart_proto.c` (frame parser, checksum, transmit register) | "length N (1..16)" | Accepts length 17, which also writes past the end of the payload buffer |

Every step ran the way a user runs it: detection, host build in Docker, test writing with self-check, approved run, protection score.

## Results across tuning rounds

| Round | What changed | Tests kept | False failures | Planted bugs caught | Protection score |
|---|---|---|---|---|---|
| 1 | Starting point | 22 | 8 | 0 of 2 | 50% |
| 2 | Second correction round; tests that stay wrong after correction are removed with the reason | 22 | 0 | 0 of 2 | 67% |
| 3 | Exact-limit round (one test at, below and above every limit, expected result from the documentation) | 36 | 0 | 1 of 2 | 59% |
| 4 | Limits that depend on earlier state are tested from the opposite state | 28 | 0 | 1 of 2 | 72% |
| 6 | Raw inputs and expected values written as formulas so the compiler does the arithmetic; execution traces show values after each line and hide variables that are not yet set | 34 | 0 | **2 of 2** | **78%** |

In round 6 the three failing tests were all real: two caught the length-17 bug and one caught the "at or above" bug. The judge called each a code bug with high confidence and quoted the documented rule. Coverage was 82% at Quick depth.

## What the rounds fixed

- **Wrong arithmetic in tests.** The model converted sensor values and XOR checksums incorrectly. Tests now write the inverted formula in C (`400 + 27 * 10`), so the compiler computes the value.
- **Misleading traces.** gdb showed a loop counter before it was declared (`i = 64`), and the judge took that leftover memory for a bug. Traces now show each variable right after its line ran and leave out variables that are not set yet.
- **Corrections that changed the question.** A corrected test must keep the situation its name describes. A corrected test that now fails because the code breaks the documentation is kept and judged again, not discarded.
- **Limits missed by one.** Limits such as `PROTO_MAX_PAYLOAD + 1` are resolved to numbers (16, 17, 18), and variable limits are given as `target + 1`, `target + 2`, `target + 3`.

## Still open

- Results vary from run to run with the same model, because test writing is not deterministic. One sample project is not an acceptance test. Step 2.2 is accepted only on a real company firmware module (see the [roadmap](../roadmap.md)).
- Some tests are still removed because they misuse Unity macros (for example `TEST_ASSERT_EQUAL_MEMORY` with a brace list). They are listed with the compiler message.
- Thorough depth (adds tests for unreached lines) was not part of this measurement.
