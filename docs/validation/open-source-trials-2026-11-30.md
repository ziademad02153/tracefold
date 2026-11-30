# Open-source trials: humanize and validators — 30 November 2026

Two public Python libraries were run through the same steps a first-time user takes: add the repository, accept the recommended setup, prepare, run the project's own tests, generate drafts, review, approve and run. The model server was the company Ollama instance; generation used `qwen3-coder:30b` and judging used `qwen3.5:35b-a3b`.

## Results

| | humanize (python-humanize/humanize) | validators (python-validators/validators) |
|---|---|---|
| Recommended setup | install + `tests` extra, `src` first | install + `crypto-eth-addresses` extra, `src` first |
| Project's own tests in Tracefold | 762 passed, 146 skipped by the project, 0 errors | 1,516 / 1,516 passed |
| Generation | 6 modules → 4 files, 121 tests, ≈ 8 min | 3 selected modules → 3 files, 46 tests, ≈ 5 min |
| Draft tests met by the current code | 117 / 121 | 37 / 46 |
| Real defects reported | `ordinal(-1)` returns `'-1th'` although documented to work for any integer | `between` documents `Raises ValueError/TypeError`, but its wrapper returns an error object instead |

## Test strength against the developers' own tests (humanize)

The same 76 planted bugs (20 per module, spread over whole files) were run against both suites. A bug counts as caught only if a test that passed on the original code fails.

| Suite | Caught |
|---|---|
| humanize's own tests (maintained for years) | 67 / 76 = **88%** |
| Tracefold, first approved draft (118 tests) | 51 / 76 = **67%** |
| Tracefold after "Write tests for these gaps" (179 tests) | 51 / 76 = **67%** |

Tracefold's in-app score after strengthening was 87%. That score plants bugs only in lines the tests already execute, so the new tests went to those gaps. The independent sample above also covers code Tracefold's tests never reach, which the strengthening did not improve. **Next step:** target unexecuted functions first, and report both numbers in the UI so the in-app score does not look better than it is.

## Failure-analysis accuracy, checked by hand

| Case | Verdict | Correct |
|---|---|---|
| humanize `ordinal(-1)` | code bug | yes |
| humanize `metric` µ vs μ (look-alike characters) | code bug → after the code-point and documented-example rules: wrong expectation | yes, after the fix |
| validators `between` ValueError / TypeError not raised | code bug (documentation contradicts behaviour) | yes |
| validators `between(None)` expected `False` | code bug | **no**; the wrapper returns an error object by design |
| validators email edge cases (4) | unclear, low confidence | appropriately cautious |

Verdicts stay labelled as AI assessments; the reviewer decides.

## Defects found in Tracefold and fixed during the trials

- Building the project wrote files into the verified source cache; installs now run from a temporary copy.
- Files generated at build time (`_version.py`) were missing from the test copy; they are recorded and recreated.
- pytest plugins declared by the project were not loaded; they are recorded at preparation and loaded explicitly.
- Recommended setup installed documentation and type-checker requirement files; it now picks runtime dependencies and test or small optional extras.
- One test without an assertion rejected the whole multi-module draft; such tests are now removed and listed, and each file is validated on its own.
- Re-exported APIs (`from validators import email`) failed the import check; package-level imports are accepted.
- Large suites exceeded the evidence limit; inventories are not duplicated and the limit fits the 5,000-case maximum.
- Coverage paths in `src/` layouts were reduced to bare file names, which broke the strength check.
- A server restart during an operation locked the project for ~15 minutes; stale locks are released at startup.
- Environment folder names were long enough to break Windows path limits; they are shortened.
- The model server dropped connections repeatedly; calls now back off and retry.

## Limits

- Two libraries with good documentation. Applications with databases, network services or GUIs are untested.
- Generation takes minutes per module and depends on an unstable shared model server.
- Docker mode was not exercised; strength and traces are host-virtualenv only.

## Second round: closing the gaps (same day)

### Test strength (humanize, same 76 planted bugs, whole-file sample)

| Change | Tracefold caught |
|---|---|
| First draft (round 1) | 67% |
| + automatic tests for lines the draft never runs, + whole-suite interference check | 75% |
| + one "write tests for these gaps" round | 76% |
| + boundary checklist (comparisons against fixed numbers), fresh draft | 75% |
| humanize's own tests, for reference | 88% |

The 80% target was **not reached**. Progress stopped at about 75–76%. The remaining misses are fine-grained constants inside formatting code (24 hours → "a day", 60 seconds → "a minute", 10²¹ thresholds), which `qwen3-coder:30b` does not reliably pin down even when listed explicitly. The in-app score now counts lines no test runs as misses, so it no longer overstates strength.

### Project kinds

| Project | Result |
|---|---|
| FastAPI service (in-memory inventory, local folder) | httpx added automatically; TestClient tests; 17/18 pass after the isolation check repaired an order-dependent test; the remaining failure is correctly marked as a wrong expectation |
| Microwave tester (PyQt5 + NI-DAQ, local folder) | config, DAQ handler, Excel writer and state machine: 91 tests. `main.py`: no longer crashes Tracefold; tests that open the main window are removed because its constructor connects to the NI-DAQ driver, which crashes without hardware, and the model does not stub it reliably. **The main window is effectively untested.** |

### New safeguards added in this round

- Coverage completion: a second file per module targets lines the first draft never ran.
- Isolation check: a failing test that passes alone is repaired as order-dependent, not reported as a bug.
- Whole-suite check: tests that leak state into other files (e.g. an active translation mock) are found and removed.
- Shared-setup detection: many tests failing with one identical product error are repaired as a test-setup mistake.
- Native crashes are explained with the project frames involved; if the repair fails, each test runs in its own process and only crashing tests are removed.
- A failed repair keeps the working tests; scenario bookkeeping mismatches no longer discard files.
- Large modules: imported helpers are sent as outlines so the module under test fits the model context; timeouts are reported as timeouts.
- Subprocess output is decoded as UTF-8 (non-ASCII output previously broke result collection).
- Environments self-heal when their files are removed by cleanup tools; stale locks are released at startup.
- Plain-language error messages with technical details on demand.

### What would move the remaining numbers

- **Hardware simulation as a platform feature**: stub known device libraries (NI-DAQ, serial, USB, sockets) automatically on hosts without devices, instead of relying on the model to write correct mocks. This is the same capability embedded testing needs, where the hardware abstraction layer (HAL) has to be mocked.
- A stronger model for gap-filling rounds only (e.g. a larger coder model) where latency allows.
