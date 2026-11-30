# Draft self-check, behaviour review and failure analysis — 30 November 2026

## What changed

| Capability | Behaviour |
|---|---|
| Background jobs | Pipeline, generation, review and failure analysis run as server jobs with live progress. Refreshing or closing the page does not stop them, and the page reconnects. A restart marks unfinished jobs *interrupted*. |
| Draft self-check | Each generated file runs against the code before anyone sees it. Tests that crash in their own code (wrong import, wrong signature, bad mock) are sent back to the model for repair, up to two rounds; any still broken are removed and listed. Tests that run but disagree with the code are kept. |
| Behaviour review | Every test is shown as a plain-language statement ("When …, … should …"). Each statement is marked as met or not met by the current code, and unmet ones carry an assessment. The reviewer keeps, removes or corrects each one. A correction is rewritten by the model and checked again. |
| Failure analysis | Each failure is classified as a likely code bug, a likely wrong expectation, or unclear, with a plain-language explanation. This runs on drafts automatically and on approved runs on request. It is labelled as an AI assessment, not evidence. |

## Measured finding: the judge needs execution facts

Three draft tests failed against a correct implementation; all three were test mistakes (one misread a `<` boundary, one called `reset()` and still expected a block, one expected the heater on at start).

| Judge | Correct verdicts on the 3 wrong expectations |
|---|---|
| `qwen3-coder:30b` (the test writer), source + diagnostic | 0/3 |
| `qwen3.5:35b-a3b` with thinking, source + diagnostic | 4/6 (boundary case wrong both times, 50–130 s each) |
| `qwen3.5:35b-a3b`, source + diagnostic + **execution trace** | **6/6**, 5–7 s each |

The trace records what every step of the failing test actually returned and the object state before each line ([step_trace.py](../../providers/step_trace.py)). In the boundary case the test's comment said `# Turn on heater` while the trace showed `update(98)` returned `False`. The judge now relies on the trace instead of the comment.

Control: the same correct tests were run against three injected real defects (door not switching the heater off, wrong sensor bound, fault not latched). The judge with traces classified all of them as `code_bug`, **6/6**, in 3–5 s.

Decision: failures are judged by a different model from the one that wrote the tests (`qwen3.5:35b-a3b`, role *Judges failures*), and always with traces when the environment is a host virtualenv. Docker-mode runs are judged without traces, so expect lower accuracy there until traces run inside the container.

## End-to-end browser check (local folder project, real model)

1. The project was imported from a local folder. Preparation and generation ran as a job with step messages, and reloading mid-job reconnected to it.
2. The draft (12 tests) opened automatically: 10 met by the code, 2 not met. Both were assessed *likely wrong expectation*, which is correct.
3. The reviewer removed one and corrected the other ("98 does not turn it on; use 97"). The rewritten test passed, leaving 11 tests.
4. Approved, then run: 11/11 passed in the isolated virtualenv.
5. A real defect was injected and the same approved suite rerun on the new revision: 10 passed, 1 failed. The comparison showed *door opening while running: Passed → Failed*. "Explain the failures" reported *1 likely bug in the code* and named the missing `heater_on = False`.

## Limits

- One small, well-documented module was used. Accuracy on large company code with sparse documentation is not yet measured; that is the next gate.
- A verdict is advice. When documentation is missing, the judge can only infer intent, and the UI says so.
- Repair can remove tests; the removed tests and the reasons are listed in the review screen.
