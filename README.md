<p align="center">
  <img src="docs/images/banner.svg" width="100%" alt="Tracefold: AI-written tests you can trust, reviewed by people and proven by running" />
</p>

<p align="center">
  <img alt="Python: available" src="https://img.shields.io/badge/Python-available-34d399?style=flat-square&logo=python&logoColor=white" />
  <img alt="C/C++ firmware: preview" src="https://img.shields.io/badge/C%2FC%2B%2B%20firmware-preview-fbbf24?style=flat-square" />
  <img alt="AI: on-premise" src="https://img.shields.io/badge/AI-on--premise%20Ollama-00aeef?style=flat-square" />
  <img alt="React + FastAPI" src="https://img.shields.io/badge/stack-React%20%C2%B7%20FastAPI-111827?style=flat-square" />
</p>

<p align="center">
  <a href="#why-tracefold">Why</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#screenshots">Screenshots</a> ·
  <a href="#what-gets-tested">What gets tested</a> ·
  <a href="#embedded-roadmap">Embedded roadmap</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#architecture">Architecture</a>
</p>

---

**Tracefold** writes tests for your project with an AI model running on your company's own server. It runs those tests itself and fixes the broken ones before you see them. Each test is then shown to you as one plain sentence to keep or remove. Once you approve, it runs them, explains every failure in plain language and gives you a ready-made fix request. After the fix, it proves the change with the **same** approved tests.

It is built for a company that makes home appliances, electronics and robots. **Python is fully supported today. C/C++ firmware (STM32 and other Cortex-M, Renesas RL78/RX, STM8, 8051, PIC, MSP430, ESP32, AVR, Arduino, RISC-V, plain C/C++) is available as a preview: it is tested on the PC with fake hardware. Simulators and real boards come next.**

## Why Tracefold

Giving a repository to a chat assistant gets you test code, but you can't be sure it's right. Tracefold is built around that gap:

| With a chat assistant | With Tracefold |
|---|---|
| Tests may not even run, or pass for the wrong reason | Every draft is trial-run, repaired and isolation-checked before you see it |
| You must read code to judge the tests | Each test is one sentence: *"When the door opens, the heater turns off"* |
| A failing test: is the code wrong or the test? | A separate judge model decides, backed by execution traces, and says why |
| "Tests pass" says nothing about their strength | **Protection score**: mistakes are planted in your code and the tests must catch them |
| The assistant may rewrite tests until they pass | Approved tests are locked by hash and reused unchanged to prove a fix |
| Code is sent to an external service | The AI runs on the company's Ollama server; code never leaves the network |

## How it works

<p align="center">
  <img src="docs/images/workflow.svg" width="100%" alt="Six steps: add project, generate, review, run, understand, fix and re-check" />
</p>

Behind step 2, every draft goes through a quality pipeline. You only review tests that already work:

<p align="center">
  <img src="docs/images/quality-pipeline.svg" width="100%" alt="Read code, write tests, trial run, self-repair, judge failures, protection score" />
</p>

There are two depths. **Quick** covers the main behaviours and is good for a first look. **Thorough** also tests the code the first round did not reach. For firmware it goes on until it finds nothing new: lines no test runs, small planted mistakes no test notices, and rules of the system file without a test. It takes as long as it needs, keeps every finished file if it is stopped, and lists **what is still not tested**. Files that have not changed reuse their earlier tests. Long jobs run in the background with progress, an estimated finish time, a Stop button and a notification when done.

## Screenshots

**Project overview.** Pick a depth and generate tests. The included test types are listed under the choice.

<p align="center"><img src="docs/images/project-overview.png" width="900" alt="Project overview with Quick/Thorough choice and test types" /></p>

**Review in plain language.** Behaviours your code does not meet come first, each with the AI's verdict.

<p align="center"><img src="docs/images/review.png" width="900" alt="Review page showing one behaviour that needs a decision, with an AI explanation" /></p>

**Results you can act on.** You get the problems found, a one-click fix request to paste into any coding assistant, then "Check again after fixing".

<p align="center"><img src="docs/images/results.png" width="900" alt="Results page with pass/fail counts, the problem found and a Copy fix request button" /></p>

## What gets tested

| Type | What it means here |
|---|---|
| **Unit** | Each function and class on its own |
| **Integration** | Modules working together through their real imports |
| **API** | Requests and responses for FastAPI / Flask projects |
| **Boundary / edge cases** | Values exactly at limits, empty and extreme inputs |
| **Negative** | Wrong or missing input is rejected the documented way |
| **Fault injection** | Simulated failures: lost sensor, missing file, no network |
| **Regression** | The same approved tests re-check every later change |
| **Smoke** | The program imports and starts |
| **Mutation** | Protection score: planted mistakes the tests must catch |
| **Coverage gaps** *(Thorough)* | Extra tests for code the first tests did not reach |

The project's **own existing tests** run as well, in the same isolated environment, so you see both side by side. Framework-aware hints cover FastAPI, Flask, Qt (pytest-qt), asyncio and command-line tools.

For **C/C++ firmware**, these are added:

| Type | What it means here |
|---|---|
| **Hardware fakes** | Every driver or HAL call is replaced by a fake whose return values each test sets (sensor readings, status codes, pin levels) |
| **Registers** | Peripheral registers are ordinary memory, so tests set inputs and check what the firmware wrote |
| **Interrupts** | Interrupt handlers are called directly as functions |
| **Exact limits** | One test at, just below and just above every documented limit, with the expected result taken from the documentation |
| **Memory safety** | Every test runs with memory and undefined-behaviour checking: out-of-bounds writes, overflows and bad pointers are reported in plain language |
| **Code checker** | A static checker (cppcheck) lists risky code without running it |
| **Virtual board** | The finished program (.elf) starts on a simulated chip; you see what it writes and whether it crashes |
| **Safety review** | Waits without a time limit and risky constructions (selected MISRA C rules) are listed in plain language |
| **Chip word size** | Firmware is built 32-bit by default, so `int`, `long` and pointers have 4 bytes as on the chip and time counters wrap around where they do on the board |

## System file and traceability

Upload the product's system file (Word, PDF, Excel or text) on the **System file** tab. It is the **expected** behaviour: tests of firmware projects are written against its accepted rules, and when the code disagrees the rule wins and the result shows expected and actual side by side. Without a system file Tracefold still finds crashes, memory errors and overflows, and says that the results are not compared with a system file. Python projects do not need one. Tracefold reads the text on this computer: rules with identifiers such as `REQ-12` or `SRS-3.1` are found exactly, and sentences with "shall", "must" or "يجب" are suggested as rules. A person accepts, edits, rejects or adds each rule; nothing counts before that. For every accepted rule the page then shows which approved tests check it (a test counts when its name, the comment above it, its body or its scenario names the rule) and whether they passed in the latest run, so untested and failing requirements stand out.

## Proven on real projects

Tracefold was run on public Python libraries using the same steps a first-time user takes ([full report](docs/validation/open-source-trials-2026-11-30.md)):

| | humanize | validators |
|---|---|---|
| Project's own tests reproduced | 762 passed, 146 skipped by the project | 1,516 / 1,516 passed |
| AI-written tests | 121 tests in about 8 min | 46 tests in about 5 min |
| Real defects reported | `ordinal(-1)` returns `'-1th'` | `between` returns an error object instead of raising |

The failure judge reached **6 / 6 correct verdicts** on injected real defects once execution traces were added ([report](docs/validation/draft-quality-2026-11-30.md)).

For C/C++ firmware, on an STM32 sample with two planted bugs (an off-by-one frame length and an "at or above" limit), both bugs were caught, no test failed falsely and the protection score reached **78%** at Quick depth ([report](docs/validation/firmware-host-2026-12-03.md)). On [CleverCoffee](https://github.com/rancilio-pid/clevercoffee), open-source espresso-machine firmware (ESP32, C++, 13 libraries), Tracefold wrote 37 tests for the heater relay, timer and scale with **no false failures**, **99%** line coverage and a protection score of **71%** ([report](docs/validation/firmware-host-2026-12-09.md)). On 31 public firmware projects, from washing machines, thermostats and an induction cooker to a drone, **536 of 615 files (87%)** can be tested on the PC with fake hardware and no manual settings ([report](docs/validation/firmware-appliance-chips-2026-12-25.md)).

## Embedded roadmap

<p align="center">
  <img src="docs/images/embedded-roadmap.svg" width="100%" alt="Roadmap: Python done, hardware simulation next, then C/C++ on the PC, then simulator and real board" />
</p>

| Step | What it brings | Done when |
|---|---|---|
| **2.1 Hardware simulation** | Device libraries (NI-DAQ, serial, GPIO, CAN, Modbus) are replaced by scripted fakes, so control software is tested with no device connected | A real company control app runs its tests on a laptop and a seeded control fault is caught |
| **2.2 C / C++ on the PC** (preview available) | Each firmware file built alone on the PC in Docker: every outside function becomes a controllable fake, hardware registers become plain memory, Unity or GoogleTest runs each test in its own process with memory checking and coverage, plus the same review and fix loop | A real company firmware module is tested on the host and a repaired build passes the same tests |
| **2.3 Simulator & real board** | Renode / QEMU runs of the real firmware image, then a lab worker that flashes, resets and reads a physical board | The same approved suite runs on simulator and hardware, with the results kept apart |

Details and acceptance rules: [docs/roadmap.md](docs/roadmap.md).

## Quick start

Requirements: **Windows**, **Python 3.11+**, **Node.js 22**, and network access to the company Ollama server. C/C++ firmware also needs **Docker Desktop** (Linux containers).

```powershell
git clone https://github.com/ziademad02153/tracefold.git
cd tracefold
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
npm ci
npm start
```

The workspace opens in your browser. Click **Add project** and choose a GitHub repository or a folder on your computer.

| Setting | Default |
|---|---|
| `OLLAMA_BASE_URL` | `http://10.11.3.181:11434` |
| Test-writing model | `qwen3-coder:30b` |
| Failure judge model | `qwen3.5:35b-a3b` |

Models can be changed in the app under **Advanced → AI models**. All settings and commands are in the [developer guide](docs/development.md).

## Architecture

<p align="center">
  <img src="docs/images/architecture.svg" width="100%" alt="Web workspace on top of a shared execution core, with Python, hardware simulation, C/C++ and simulator/lab providers" />
</p>

| Part | Where |
|---|---|
| Web workspace (React, TypeScript, Vite) | [`src/`](src) |
| API and composition (FastAPI) | [`app.py`](app.py), [`execution_api.py`](execution_api.py) |
| Shared lifecycle: approval, runs, background jobs | [`execution_core/`](execution_core) |
| Python provider: environments, generation, quality checks, mutation | [`providers/`](providers) |
| C/C++ firmware provider and its Docker harness | [`providers/cpp_*.py`](providers), [`runner/cpp/`](runner/cpp) |
| Sample project | [`examples/demo-oven/`](examples/demo-oven) |

Each test run uses an isolated virtual environment with no credentials passed in. Approved suites are locked by SHA-256 hash, so nothing runs unless a person approved it. More detail: [architecture](docs/architecture/overview.md).

## Documentation

| | |
|---|---|
| [Developer guide](docs/development.md) | Setup, configuration, verification commands |
| [Architecture](docs/architecture/overview.md) | How the code is organised |
| [Roadmap](docs/roadmap.md) | Embedded phases and acceptance rules |
| [Validation](docs/validation/README.md) | Measured results on real projects |
| [Contributing](CONTRIBUTING.md) | How to propose changes |

---

<p align="center"><sub>Tracefold · internal testing platform · Python today, C/C++ firmware in preview</sub></p>
