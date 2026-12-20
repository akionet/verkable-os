---
type: arch-snapshot
repo: verkable-os
commit: e50f817
refreshed: 2026-12-20
refreshed_by: claude-code
guidance: docs/architecture/GUIDANCE.md   # not written yet; Emily owns it
---
# verkable-os: architecture snapshot

What the repo *is* today, for agents that design without reading the code (SDLC-001).
Describes, doesn't prescribe. First snapshot, written for ACE-001 (vault
`platforms/verkable/epics/ACE-001`).

## Purpose and boundaries
- Owns: the open-source (Apache-2.0) workflow engine `navigator_orchestrator`: registered graphs with typed
  inputs and outputs, injected model clients, versioned prompts, YAML judges, durable human gates, a CLI, a
  run API, and the read-only Observe report API (OBS-001 B1).
- Does not own: any CuisineSavvy workflow, prompt or data (those live in private nav-savvy-core, which still
  runs its own copy of the engine; convergence is CONV-001). The operator UI is verkable-app.
- Python distribution name is still `navigator-orchestrator-api` (v0.1.0, pre-release); the README title still
  says navigator-orchestrator-api.

## Runtime and deployment
- Python 3.12, uv, hatchling wheel of `src/navigator_orchestrator`. Console script `navigator-orchestrator`
  (`sdk/cli.py:main`).
- Optional server: FastAPI `api/app.py` under uvicorn (`--extra server`).
- Model: `NAVIGATOR_MODEL=<provider>:<model>`; the default is `fake:` (offline, $0), asserted by
  `tests/test_policy.py`. Provider extras: `anthropic`, `bedrock`, `vertex` (no `xai`). `engine/llm.py::make_client`
  is the only place a provider is named (docs/providers.md, three seams).
- No hosted environment. CI: `.github/workflows/ci.yml`, one hermetic job (lint, mypy --strict, pytest) with
  Redis and Postgres service containers; `LIVE_LLM` is never set in CI.

## Module map
| Area | Paths | What it does |
|---|---|---|
| Engine | `src/navigator_orchestrator/engine/` | runner, state, checkpoint (SQLite default, Postgres extra), cache (memory/Redis), `deps.py` (`Deps.llm`, default `FakeChatModel`), `llm.py` (provider aliases, `FakeChatModel`, `text_of`, `usage_of`), policy, prompts, purity, observability (OpenTelemetry) |
| SDK (authoring + CLI) | `src/navigator_orchestrator/sdk/` | `cli.py` (argparse subcommands: check, runs, show, schema sync/show/validate/diff, run, decide), `project.py` (manifest loader), `judge.py` (YAML judges), `context.py` (`Ctx`, `ModelAccess`), loader, registry, templates, preflight, schema, service, execution, run/runner |
| Store | `src/navigator_orchestrator/store/` | run store interface, in-memory store, event models, run log |
| API | `src/navigator_orchestrator/api/` | run API routes and authz |
| Observe | `src/navigator_orchestrator/observe/` | read-only, tenant-scoped report API over a ReportSource (vault first); OpenAPI generated to `docs/openapi/` |
| Built-in samples | `src/navigator_orchestrator/workflows/{echo,approval}`, `templates/doc_qa.py`, `prompts/` | engine-owned minimal workflows |
| Workflow projects | `workflows/` (sample: `workflows/kyc/`) | definitions only; the engine never imports this directory |

## Extension model (what a designer plugs into)
- **Workflow project** = a directory containing `navigator-orchestrator.toml`, found by walking up from the cwd
  (`sdk/project.py: find_manifest, load_project, parse_project`, TOML via `tomllib`). Recognised tables today:
  `[paths]` (schemas, flows, judges, prompts, templates), `[schemas.<name>]` (backend, method, path, source)
  and `[backends.<name>]` (base_url, token_env, timeout; env-var expansion, no secrets). Unknown tables are not
  parsed into `Project`; a new table means extending `parse_project` and the `Project` dataclass.
- **Steps**: declarative engine executors (`data`, `lookup`, `rules`, `validate`, `gate`, `service`), injected
  Python hooks receiving `Ctx`, and templates (`Template(name, params, publishes, result_schema, steps)`).
  Intermediate pool values are untyped by rule (`tests/test_param_schema.py`).
- **Judges**: one YAML file each in `[paths] judges` (id, version, applies_to, before, inputs, on_fail, prompt,
  temperature). Single hop, no tools; any failure (model error, unparseable reply, no credential) blocks.
- **Model calls**: hooks use `ctx.ai` (`ModelAccess`): `draft(prompt_ref, **values)` renders a versioned prompt;
  `ask(text, temperature=)`; when `output_schema` is set it calls LangChain `with_structured_output(schema)`
  (covered by `tests/test_structured_output.py`). Judges parse a text verdict rather than using structured output.
- **Prompts**: versioned files `prompts/<id>/<n>.md`, loaded through `deps.prompts`.

## Data
- No database of record. Run state: LangGraph checkpoints (SQLite at `NAVIGATOR_CHECKPOINTS`, Postgres extra),
  run logs under `NAVIGATOR_RUNS_DIR`, prompts under `NAVIGATOR_PROMPTS_DIR`. Observe reads reports from a
  configured source; it writes nothing.

## Interfaces
- Provides: CLI `navigator-orchestrator`; run API (`/workflows`, runs, decisions, log, source); Observe
  `/v1/orgs/...` (read-only, contract `docs/openapi/observe.v1.json`, consumed by verkable-app).
- Consumes: model providers through LangChain; project-declared backends over HTTP (`service` step).

## Feature flags
None (`*_ENABLED` absent). Behaviour is selected by manifest, env vars and CLI arguments.

## Testing
- `make check` = ruff lint and format check, `mypy --strict`, pytest (unit plus pytest-bdd features); hermetic on
  `FakeChatModel`. `make test-live` (marker `live`, `LIVE_LLM=true`) is the only provider-calling path.
- Guards a designer must keep green: `tests/test_sdk_isolation.py` (AST import scan: platform never imports the
  authoring SDK), `tests/test_example_workflow_is_removable.py` (nothing in src/tests/features/.github may name a
  workflow under `workflows/`), `tests/test_purity.py`, `tests/test_policy.py` (default model `fake:`),
  `tests/test_license.py`.
- Traceability: acceptance IDs are registered pytest markers in `pyproject.toml` (e.g. `OBS-001-B1-01`).

## Known constraints and debt
- Frozen engine copy: verkable-os has not taken nav-savvy-core's engine changes since 2026-08-13 (`378db4b`);
  CONV-001 will converge them.
- Package and README still carry the old `navigator-orchestrator-api` name.
- `sdk/judge.py`'s docstring still uses wording from the original private scenario (a plant-based judge
  example); worth a scrub check against `EXTRACTION.md`.
- No `xai` provider alias; adding one is Seam 2 (one alias row plus an optional extra).
- No GUIDANCE.md yet.

<!-- facts:begin -->
## Facts (generated)

Generated by `vault/scripts/arch_extract.py` at commit `e50f817` (2026-11-15). Do not edit this block; rerun the script.

- Stack detected: python; 198 tracked files
- Tests: 14 feature files, 54 pytest modules

### Top-level layout (tracked files)

`src` 67, `tests` 53, `features` 27, `workflows` 23, `.` 13, `docs` 9, `prompts` 3, `examples` 2
`.github` 1

### HTTP routes (14)

- `src/navigator_orchestrator/api/routes.py`: `GET /healthz`; `GET /workflows`; `GET /workflows/{name}/runs`; `POST /workflows/{name}/runs`; `GET /workflows/{name}/runs/{run_id}`; `POST /workflows/{name}/runs/{run_id}/decisions`; `GET /workflows/{name}/runs/{run_id}/log`; `GET /workflows/{name}/source`
- `src/navigator_orchestrator/observe/routes.py`: `GET /v1/orgs`; `GET /v1/orgs/{org}/spaces`; `GET /v1/orgs/{org}/spaces/{space}/pending`; `GET /v1/orgs/{org}/spaces/{space}/reports`; `GET /v1/orgs/{org}/spaces/{space}/reports/{report_id}`; `GET /v1/orgs/{org}/spaces/{space}/trends`

### Mongo collections referenced (0)

_none found_

### Feature flags (`*_ENABLED`) in code (0)

_none found_

### Environment variables read (6)

`NAVIGATOR_ACTOR`, `NAVIGATOR_CHECKPOINTS`, `NAVIGATOR_MODEL`, `NAVIGATOR_PROMPTS_DIR`, `NAVIGATOR_RUNS_DIR`, `USERNAME`

### Python dependencies

`fastapi`, `httpx`, `jsonschema`, `langchain`, `langchain-core`, `langgraph`, `opentelemetry-api`, `opentelemetry-sdk`, `pydantic`, `pydantic-settings`
`pyyaml`, `redis`, `sse-starlette`

<!-- facts:end -->
