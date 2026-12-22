---
type: arch-snapshot
repo: verkable-os
commit: e86995d
refreshed: 2026-12-22
refreshed_by: claude-code
guidance: docs/architecture/GUIDANCE.md   # not written yet; Emily owns it
---
# verkable-os: architecture snapshot

What the repo *is* today, for agents that design without reading the code (SDLC-001).
Describes, doesn't prescribe. First written for ACE-001 (vault `platforms/verkable/epics/ACE-001`);
refreshed after its engine slices A1-A6 merged.

## Purpose and boundaries
- Owns: the open-source (Apache-2.0) workflow engine `navigator_orchestrator`: registered graphs with typed
  inputs and outputs, injected model clients, versioned prompts, YAML judges, durable human gates, a CLI, a
  run API, the read-only Observe report API (OBS-001 B1), and the ACE harness (ACE-001): offline training of
  scoped rule playbooks from human corrections.
- Does not own: any CuisineSavvy workflow, prompt or data (those live in private nav-savvy-core, which still
  runs its own copy of the engine; convergence is CONV-001). The operator UI is verkable-app. Tenant ACE
  projects (adapters, prompts, data) live in private `akionet/ace-projects`, which installs verkable-os as a git
  dependency pinned by commit (ACE-001 D7); verkable-os carries only generic features and synthetic demos.
- Python distribution name is still `navigator-orchestrator-api` (v0.1.0, pre-release); the README title still
  says navigator-orchestrator-api.

## Runtime and deployment
- Python 3.12, uv, hatchling wheel of `src/navigator_orchestrator`. Console script `navigator-orchestrator`
  (`sdk/cli.py:main`).
- Optional server: FastAPI `api/app.py` under uvicorn (`--extra server`).
- Model: `NAVIGATOR_MODEL=<provider>:<model>`; the default is `fake:` (offline, $0), asserted by
  `tests/test_policy.py`. Provider extras: `anthropic`, `bedrock`, `vertex`, `xai` (added for ACE replay of a Grok recommender). `engine/llm.py::make_client`
  is the only place a provider is named (docs/providers.md, three seams).
- No hosted environment. CI: `.github/workflows/ci.yml`: the hermetic check job (lint, mypy --strict, pytest) with
  Redis and Postgres service containers; an acceptance-ID traceability job; and `workflows removable`, which
  deletes every directory under `workflows/` and reruns pytest. `LIVE_LLM` is never set in CI.

## Module map
| Area | Paths | What it does |
|---|---|---|
| Engine | `src/navigator_orchestrator/engine/` | runner, state, checkpoint (SQLite default, Postgres extra), cache (memory/Redis), `deps.py` (`Deps.llm`, default `FakeChatModel`), `llm.py` (provider aliases, `FakeChatModel`, `text_of`, `usage_of`), policy, prompts, purity, observability (OpenTelemetry) |
| SDK (authoring + CLI) | `src/navigator_orchestrator/sdk/` | `cli.py` (argparse subcommands: check, runs, show, schema sync/show/validate/diff, run, decide, ace validate/select/eval/train/promote), `project.py` (manifest loader), `judge.py` (YAML judges), `context.py` (`Ctx`, `ModelAccess`), loader, registry, templates, preflight, schema, service, execution, run/runner |
| Store | `src/navigator_orchestrator/store/` | run store interface, in-memory store, event models, run log |
| API | `src/navigator_orchestrator/api/` | run API routes and authz |
| ACE | `src/navigator_orchestrator/ace/` | `playbook.py` + `selection.py` (contract, load, scope matcher, `select`), `config.py` (the `[ace]` manifest table), `dataset.py` (adapter seam, hashed examples and images), `agents.py` (generator, evaluator/reflector, curator as agent YAMLs), `runner.py` (eval and train loops, epochs, seeded split), `split.py` (fixed external test set), `curator.py` (delta operations, dedup, counters), `promote.py` (holdout regression check, `diff.md`), `ledger.py` (immutable run directory), `schema/` (six JSON schemas) |
| Observe | `src/navigator_orchestrator/observe/` | read-only, tenant-scoped report API over a ReportSource (vault first); OpenAPI generated to `docs/openapi/` |
| Built-in samples | `src/navigator_orchestrator/workflows/{echo,approval}`, `templates/doc_qa.py`, `prompts/` | engine-owned minimal workflows |
| Workflow projects | `workflows/` (samples: `workflows/kyc/`, `workflows/ace-support-triage/`, the synthetic ACE reference) | definitions only; the engine never imports this directory |

## Extension model (what a designer plugs into)
- **Workflow project** = a directory containing `navigator-orchestrator.toml`, found by walking up from the cwd
  (`sdk/project.py: find_manifest, load_project, parse_project`, TOML via `tomllib`). Recognised tables today:
  `[paths]` (schemas, flows, judges, prompts, templates), `[schemas.<name>]` (backend, method, path, source)
  `[backends.<name>]` (base_url, token_env, timeout; env-var expansion, no secrets) and `[ace]` (kept raw on
  `Project.ace`, interpreted by `ace/config.py`). Other tables are not parsed into `Project`; a new table means extending `parse_project` and the `Project` dataclass.
- **Steps**: declarative engine executors (`data`, `lookup`, `rules`, `validate`, `gate`, `service`), injected
  Python hooks receiving `Ctx`, and templates (`Template(name, params, publishes, result_schema, steps)`).
  Intermediate pool values are untyped by rule (`tests/test_param_schema.py`).
- **Judges**: one YAML file each in `[paths] judges` (id, version, applies_to, before, inputs, on_fail, prompt,
  temperature). Single hop, no tools; any failure (model error, unparseable reply, no credential) blocks.
- **Model calls**: hooks use `ctx.ai` (`ModelAccess`): `draft(prompt_ref, **values)` renders a versioned prompt;
  `ask(text, temperature=)`; when `output_schema` is set it calls LangChain `with_structured_output(schema)`
  (covered by `tests/test_structured_output.py`). `ask(..., images=[(media_type, bytes)])` appends LangChain
  standard base64 image blocks (`human_message`, ACE-001 A5). Judges parse a text verdict rather than using
  structured output.
- **Prompts**: versioned files `prompts/<id>/<n>.md`, loaded through `deps.prompts`.
- **ACE project** (docs/ace.md, "five pieces"): an `[ace]` table in the manifest, a dataset adapter yielding
  `verkable.ace-example/1` items (sha256-verified; optional hashed images, refused up front for a model without
  image support), agent YAMLs and prompts for generator, reflector and curator, a seed `playbook.yaml` of scoped
  rules, and fakes for hermetic tests. `ace train` grows a candidate playbook by delta operations only (add, edit,
  retire, merge, propose scope) and `ace promote --check` passes it only if holdout agreement does not regress.
  Nothing promotes by itself. `--test-set FILE` scores a fixed, never-trained list of example ids (A6).

## Data
- No database of record. Run state: LangGraph checkpoints (SQLite at `NAVIGATOR_CHECKPOINTS`, Postgres extra),
  run logs under `NAVIGATOR_RUNS_DIR`, prompts under `NAVIGATOR_PROMPTS_DIR`. Observe reads reports from a
  configured source; it writes nothing.
- ACE runs: `ace/runs/<run-id>/` in the project, written once and never overwritten (`run.json` manifest with the
  sha256 of every file, `dataset.json`, `trace.jsonl`, `metrics.json`, `playbook.yaml`, `playbook.candidate.yaml`,
  `diff.md`, `prompts/`). Contracts: `verkable.ace-playbook/1`, `ace-example/1`, `ace-run/1` (plus delta,
  reflection and curation schemas) under `ace/schema/`.

## Interfaces
- Provides: CLI `navigator-orchestrator` (including `ace`); the `navigator_orchestrator.ace` library; run API (`/workflows`, runs, decisions, log, source); Observe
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
- Traceability: acceptance IDs are registered pytest markers in `pyproject.toml` (e.g. `OBS-001-B1-01`), and
  the CI `spec traceability` job fails if a listed ID (ACE-001 A1-01 to A6-01) has no tagged scenario in `features/`.
- ACE tests replay `fakes.json` through `FakeChatModel`; the reference workflow's goldens must stay byte-identical.

## Known constraints and debt
- Frozen engine copy: verkable-os has not taken nav-savvy-core's engine changes since 2026-08-13 (`378db4b`);
  CONV-001 will converge them.
- Package and README still carry the old `navigator-orchestrator-api` name.
- `sdk/judge.py`'s docstring still uses wording from the original private scenario (a plant-based judge
  example); worth a scrub check against `EXTRACTION.md`.
- No GUIDANCE.md yet.

<!-- facts:begin -->
## Facts (generated)

Generated by `vault/scripts/arch_extract.py` at commit `e86995d` (2026-12-22). Do not edit this block; rerun the script.

- Stack detected: python; 301 tracked files
- Tests: 20 feature files, 66 pytest modules

### Top-level layout (tracked files)

`tests` 90, `src` 84, `workflows` 58, `features` 39, `.` 13, `docs` 11, `prompts` 3, `examples` 2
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
