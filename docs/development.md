# Developer guide

Engineering setup belongs here; the root README remains a product overview. Run commands from the repository root. The validated Windows application setup uses Node.js 22/npm and Python 3.13; repository workloads run in the Docker provider (Python 3.11/Linux) when Docker is available, otherwise in an isolated per-project virtualenv on an installed host Python.

## Setup

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
npm.cmd ci
docker build -t tracefold-pytest:1 runner
docker build -t tracefold-cpp:3 runner/cpp
docker build -t tracefold-board:1 runner/board
```

The second image is for C/C++ firmware (gcc/g++, gdb, gcov, cppcheck, Unity, GoogleTest, fff, AVR headers). Tracefold builds it on first use if it is missing; building it ahead saves a few minutes on the first firmware run.

Docker Desktop must use Linux containers. GitHub/registry access supports acquisition/preparation; company Ollama access is needed for real generation, not existing-test execution.

## Run the application

```powershell
npm start
```

The launcher starts/reuses the Tracefold API on 127.0.0.1:8001 and the page on 127.0.0.1:3000 (5173 when another program uses 3000), checks readiness and opens the workspace. Ctrl+C stops only processes it started.

Before the first use on a new computer or network, `npm run check` says whether everything is ready: Docker and its images, the ports, the AI server, each model, and one real test written and run for a tiny firmware file. It changes no project. `npm run check -- --quick` skips the AI trial.

After `npm run build`, restart FastAPI to serve the compiled interface at port 8001:

```powershell
.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8001
```

Do not start a second backend if an existing process owns that port. OpenAPI is available at http://127.0.0.1:8001/docs. Local binding is not a shared deployment configuration.

## Configuration

| Variable | Behavior |
|---|---|
| OLLAMA_BASE_URL | Company model base URL; default http://10.11.3.181:11434 |
| TRACEFOLD_OCR_MODEL | Model that reads pictures and scanned pages of a system file; default: the first installed model with "ocr" in its name |
| TRACEFOLD_TEST_MODEL | Fallback generation model when none is saved from the UI; default qwen3-coder:30b ([selection record](validation/model-selection-2026-11-30.md)) |
| TRACEFOLD_REVIEW_MODEL | Fallback PR-review and file-workbench model; default qwen3-coder:30b |
| TRACEFOLD_TRIAGE_MODEL | Fallback model that judges failures; default qwen3.5:35b-a3b ([why](validation/draft-quality-2026-11-30.md)) |
| TRACEFOLD_JOB_WORKERS | Concurrent background jobs (generation, review, analysis); default 2 |
| TRACEFOLD_EXECUTION_MODE | `auto` (Docker if running, else host virtualenv), `docker` or `local` |
| TRACEFOLD_ENVIRONMENTS_DIR | Host virtualenvs; defaults to `environments` in the application data folder |
| TRACEFOLD_DATA_DIR | Application data folder; new installations default to a sibling directory named after the checkout, e.g. E:\Tracefold-data for E:\Tracefold |
| DATABASE_URL | SQLAlchemy URL; defaults to tracefold.db inside the application data folder |
| POSTGRES_PASSWORD | Required by optional PostgreSQL Compose service |

The app reads process variables, not automatically loaded .env files. The model chosen on the project page is saved in model_settings.json in the application data folder and applies to generation and review. Switching database URLs does not migrate reports. Compose starts PostgreSQL only; PostgreSQL/migration acceptance is open.

## Verification

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -t . -v
npm run build
npm run test:ui
.venv\Scripts\python.exe scripts/check_documentation.py
git diff --check
```

`tests/` is a package; `-t .` keeps application imports and shared test helpers explicit. A focused example is `python -m unittest tests.test_execution_core -v` using the project virtual environment.

The browser regression suite requires the frontend/backend to be running. It uses controlled API fixtures and does not alter live projects or request model/container execution. It launches installed Microsoft Edge; set `TRACEFOLD_BROWSER_PATH` to another Chromium executable when needed. `TRACEFOLD_TEST_BASE_URL` overrides http://127.0.0.1:5173. Results go to ui-regression inside the application data folder, outside the source checkout by default. Real-model/container acceptance is recorded separately in the validation index.

Eight tests depend on Docker readiness. Start Docker and build the bootstrap before full execution acceptance; report skips explicitly. Container preparation requires registry access. The suite is not a real-model accuracy benchmark or company-project acceptance. An existing SQLite cleanup ResourceWarning is a known non-failing finding.

## Source and data boundaries

- Backend modules remain at their established paths to preserve application imports, startup and stored runtime locations.
- Root test_runner.py is a compatibility execution module, not a regression file. Do not move it based on filename alone.
- Test modules live under tests/. Shared helper imports use tests.test_execution_core.
- New installations keep tracefold.db and snapshots/ in the application data folder, outside source. Set TRACEFOLD_DATA_DIR to choose its location. DATABASE_URL can independently select a database.
- Existing installations with root tracefold.db or .tracefold/snapshots retain those legacy locations until explicitly migrated, so an update cannot silently replace saved work with an empty database. Stop the backend before moving the database and snapshots together, verify integrity, then restart. Do not delete snapshots referenced by reports.
- The local E:\Tracefold checkout was migrated to E:\Tracefold-data. Its reviewed database and 93 snapshot files retained their hashes. Temporary UI review output was archived under E:\Tracefold-data\review-output rather than included in source. Historical validation records describe their original artifact locations.
- .venv/, node_modules/, dist/, Python bytecode and Docker images are dependencies/build caches, not imported project source. Editor settings hide generated folders without deleting required libraries.
- README screenshots and diagrams live in docs/images/. Screenshots use the bundled sample project only, never company code.

## Documentation changes

Update the authoritative topic in [the index](README.md) and correct relative links when moving a document. `scripts/check_documentation.py` reports broken local links.
