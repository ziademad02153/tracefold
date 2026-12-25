# As-built architecture

This is the authoritative architecture reference for the code as it is today.

## Dependency direction

```text
React workspace → FastAPI adapters → ExecutionService
                                  ├── SQL profiles / suites / runs
                                  ├── injected immutable snapshot acquisition
                                  └── Provider contracts
                                        └── PythonRepositoryProvider
                                             ├── AST/context discovery
                                             ├── company Ollama generation
                                             ├── isolated pip preparation
                                             └── pinned native pytest executor

Advisory PR review and earlier focused file/function tooling remain separate paths.
```

## Responsibilities

| Boundary | Implementation |
|---|---|
| Composition and project/PR APIs | [app.py](../../app.py) |
| Generic execution HTTP adapter | [execution_api.py](../../execution_api.py) |
| Contracts, policy and reconciliation | [execution_core/contracts.py](../../execution_core/contracts.py) |
| Profiles, hash approval, lifecycle, persistence and comparison | [execution_core/service.py](../../execution_core/service.py) |
| Verified source acquisition | [snapshot_store.py](../../snapshot_store.py) |
| Python preparation/native execution | [providers/python_repository.py](../../providers/python_repository.py) |
| Bounded generation/context | [providers/python_generation.py](../../providers/python_generation.py) |
| Provider-specific UI options | [src/providers](../../src/providers/) |
| Generic execution/suite UI | [RepositoryExecution](../../src/RepositoryExecution.tsx), [RepositorySuiteFlow](../../src/RepositorySuiteFlow.tsx) |

Core/HTTP imports are guarded by regression checks. Configuration and environment IDs are provider-owned. Generation is an optional capability extension, not a requirement for every provider. A non-Python contract fixture uses device identities, a feature file and emulator-like environment; it proves contract behavior, not a second runtime implementation.

## Execution identities

A profile fixes source, provider/version, configuration and policy. A suite independently hashes approved files and origin/context metadata. A run retains source/profile/environment and suite identities plus the environment manifest. Rebuilds do not rewrite earlier run manifests. New source revisions require their own profiles/prepared environments.

SQLite is the local default through SQLAlchemy. PostgreSQL configuration exists but migration/integration/recovery acceptance remains open. Tables are created on startup; there is no established production migration service.

Application data now resolves through [runtime_paths.py](../../runtime_paths.py). New checkouts default to a sibling data directory; this local E:\Tracefold installation uses E:\Tracefold-data for its database and snapshots. TRACEFOLD_DATA_DIR overrides the location and DATABASE_URL independently selects a database. Legacy locations remain compatible until explicitly migrated. Moving local data outside source is housekeeping, not distributed storage, a backup system or multi-user deployment acceptance.

Because the app has no sign-in, the API only answers requests addressed to this computer: a request whose `Host` is not `localhost`, `127.0.0.1` or `::1` is refused (this blocks DNS-rebinding pages), and a changing request (POST, PUT, PATCH, DELETE) from another web site's page (a foreign `Origin`, or `Sec-Fetch-Site: cross-site`) is refused too. Extra names can be allowed with `TRACEFOLD_ALLOWED_HOSTS`. This protects one person's computer; it is not user authentication.

There is currently no authenticated user/project membership boundary. The connected-repository check verifies that a repository exists in the local workspace, not that a particular user is authorized. Consequently, binding the existing API to a shared address or adding DNS/login UI is insufficient. [Phase 3: Team service](../roadmap.md#phase-3-team-service) owns the required authorization, migration, worker and operational work.

## Preparation and execution

The downloader receives approved registry wheel specifications without repository source or application credentials. Installation/build hooks run offline in an isolated container. The prepared image pins the native executor and records runtime, package and script identities.

Execution uses read-only source/control mounts, non-root identity, no network, dropped capabilities and bounded resources. Existing/generated phases use separate fresh source copies under the same pinned image. Generated overlays cannot overwrite source files. Baseline CLI selection and explicit generated-file selection are retained in effective configuration.

Native case IDs/phases, configuration and artifacts return through the provider. Core verifies text-artifact checksums, normalizes outcomes and reconciles them with collection inventory. Missing/duplicate/unknown evidence is blocked. Explicitly empty existing baselines are distinguishable from collection/import failures.

## Limits and open findings

- C/C++ firmware has its own provider ([cpp_repository.py](../../providers/cpp_repository.py)) that always runs in Docker (`tracefold-cpp:3`, no network, non-root, 3 GB memory, 512 processes). The in-container harness ([cpp_harness.py](../../providers/cpp_harness.py)) builds each module alone, turns every unresolved outside function into an fff fake, maps peripheral register addresses as ordinary memory and runs every test in its own process with AddressSanitizer/UBSan. Generation and quality checks live in [cpp_generation.py](../../providers/cpp_generation.py); planted mistakes for the protection score in [cpp_mutation.py](../../providers/cpp_mutation.py). Projects are matched to a provider automatically when the profile is created.
- Requirements ([requirements_store.py](../../requirements_store.py)) are read on this computer from Word (XML inside the .docx), Excel, PDF (pypdf) or text, with size limits (15 MB upload, 60 MB unpacked, 2 million characters) and XML entity declarations refused. Found rules stay proposals until a person accepts them; decisions are saved with a version token, so two windows cannot overwrite each other. Traceability links an accepted rule to approved tests that name its identifier (in the test name, the comment above it, its body or its scenario description) and to the latest run of those tests.
- Accepted rules reach every operation of a project through `SYSTEM_RULES` ([contracts.py](../../execution_core/contracts.py)), set by the service. [system_file_ai.py](../../system_file_ai.py) reads pictures with the model named in `TRACEFOLD_OCR_MODEL`, or else the first installed model whose name contains `ocr`, and proposes rules from prose; a rule whose quote or numbers are not in the document is refused.
- Exporting approved tests writes only inside the chosen folder, never overwrites a different existing file, and refuses unapproved suites. Export to GitHub works on a `tracefold/` branch, updates only files it created and opens a pull request whose text states the latest real run result.
- One Python/pip/pytest provider with two execution targets. Docker (Python 3.11/Linux, offline, non-root) is the sandbox. Without Docker, each distinct runtime/dependency set gets its own virtualenv under the data folder ([local_environment.py](../../providers/local_environment.py)). Test processes get a minimal environment without credentials, but run with the operator's permissions: this mode isolates dependencies and is **not** a security sandbox. Run untrusted code only in Docker mode.
- The automated pipeline prepares the environment and produces a **draft** suite only. It never approves its own output; an engineer approves the exact hash before anything runs.
- Long operations (pipeline, generation, review, failure analysis) are background jobs ([jobs.py](../../execution_core/jobs.py)) with persisted progress and results; a restart marks unfinished jobs interrupted. Jobs run in a bounded in-process pool: there is no separate worker service or cancellation yet.
- Every draft file is executed before review ([python_quality.py](../../providers/python_quality.py)). Tests that crash in their own code are repaired (two rounds) or removed; tests that disagree with the code are kept and assessed. Failure assessments use a separate judging model plus a step-by-step execution trace ([step_trace.py](../../providers/step_trace.py)); they are advisory and stored apart from native evidence.
- Generation runs one module per model call, each with its own time budget. Modules that fail validation are listed in the draft's `skipped_modules` rather than silently dropped.
- No automatic uv/Poetry/workspace/service/GPU/device orchestration.
- Generation uses bounded selected modules and one-hop context, not a complete repository dependency graph. Structural checks do not establish semantic test quality.
- Native evidence is bounded inline text; large/binary artifacts require storage/contract evolution.
- Jobs are synchronous; durable scheduling/cancellation, aggregate quotas and preparation disk limits remain open for shared use.
- The source connector is public GitHub only. Runtime-neutral contracts do not imply private/source-host support.
- Default source bounds: 16 MB compressed, 64 MB expanded, 5,000 files, 8 MB/file. Case limit: 5,000.
- Default worker bounds: 1 GB/2 CPUs/128 PIDs, 256 MB temporary space, preparation 360 seconds, repository execution 120 seconds. These are policies, not capacity guarantees.
- Company acceptance, shared authorization, retention/backup and image/cache cleanup are open gates, not solved by this document.

Future providers can reuse demonstrated lifecycle/evidence contracts but may require versioned extensions. No claim of zero future schema evolution is made.
