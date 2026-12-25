# Engineering documentation

The root [README](../README.md) explains what Tracefold is and how to use it. This folder holds the engineering references.

| Topic | Reference |
|---|---|
| How the code is organised | [Architecture](architecture/overview.md) |
| Setup, commands and configuration | [Developer guide](development.md) |
| What comes next (embedded and beyond) | [Roadmap](roadmap.md) |
| Measured results on real projects | [Validation](validation/README.md) |
| How to contribute | [Contribution guide](../CONTRIBUTING.md) |

## Repository layout

| Path | Contents |
|---|---|
| `src/` | React + TypeScript web interface |
| `app.py`, `execution_api.py` | FastAPI application and HTTP endpoints |
| `execution_core/` | Provider-neutral lifecycle: profiles, approval, runs, background jobs |
| `providers/` | Language providers (Python today; embedded next) |
| `examples/demo-oven/` | Small sample project with one deliberate bug; add it as a folder to try Tracefold |
| `tests/` | Backend regressions (`tests/ui/` holds the browser checks) |
| `docs/images/` | README screenshots and diagrams |

Runtime data (database, source snapshots, prepared environments) lives outside the checkout, in the application data folder.
