# Generation model selection and review-gate check — 30 November 2026

## Question

Which model on the company Ollama server (`http://10.11.3.181:11434`, Ollama 0.40.4) should be the default for test generation, and does the pipeline still enforce engineer approval?

## Method

A small, fully specified module (an oven heater controller: target range, door interlock, hysteresis, sensor-fault latch) was given to each model with the same prompt and JSON schema. The docstring is the specification. For each response:

1. Parse the JSON and the generated Python.
2. Run the tests against the correct implementation. Every failure there is a **false failure**: the model asserted something the specification does not say.
3. Run the same tests against five single-fault mutants (exclusive range bound, door not stopping the heater, wrong hysteresis threshold, fault not latched, wrong sensor bound). A mutant is **killed** if the suite fails on it.

One module and five mutants is a small sample. It compares models; it does not measure absolute test quality on company code.

## Results

| Model | Time | Output | Tests | False failures on correct code | Mutants killed |
|---|---:|---|---:|---:|---:|
| `qwen3-coder:30b` (run 1) | 59 s | valid | 14 | 1 | 5/5 |
| `qwen3-coder:30b` (run 2) | 65 s | valid | 14 | 1 | 5/5 |
| `qwen3.5:35b-a3b` | 180 s | valid | 16 | 0 | 4/5 |
| `gemma4:e4b` (2 runs) | 20–56 s | **invalid Python both times** | – | – | – |
| `gpt-oss:20b`, `qwen3.6:latest` | – | server reset the connection | – | – | – |

The server reset several connections during the runs (WinError 10054/10051), so the missing rows are not a verdict on those models.

## Decision

- The default for generation and PR review is now `qwen3-coder:30b`: valid output every time, all seeded faults detected, about one minute per module.
- `qwen3.5:35b-a3b` produced no false failures but was about three times slower and missed one fault. It is a reasonable manual choice for small, critical modules.
- `gemma4:e4b` is no longer the default.
- The 120B models were not benchmarked. Per-module latency would make whole-project generation impractical on this shared server.
- Engineers can change the model from the project page (**Generation model**). The selection is saved in `model_settings.json` in the application data folder. `TRACEFOLD_TEST_MODEL` and `TRACEFOLD_REVIEW_MODEL` remain the fallback.
- Generation now retries once when the server drops the connection.

## Live end-to-end check (isolated data directory)

On a local folder project, the following was confirmed against a running backend:

- **Discovery:** recommended the host runtime (3.13) because Docker was not running.
- **Environment:** preparation created a dedicated virtualenv under the data directory.
- **Pipeline output:** the pipeline returned a draft with no runs.
- **Approval gate:** running the unapproved draft was refused with HTTP 422.
- **Approved run:** after approval, the suite ran in the isolated virtualenv: 10 tests, 8 passed, 2 failed, 95 % line coverage.
- **What the failures were:** both failures were wrong expectations written by the model. The implementation matches its specification. This is the reason generated tests stay drafts until reviewed.
- **Unreliable first attempt:** the first generation attempt in this check failed with HTTP 422 after 107 s; the retry succeeded in 19 s.
