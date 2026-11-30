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
