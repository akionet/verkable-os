"""A workflow project's ACE settings: the `[ace]` manifest table and its agents.

A project opts into ACE by adding a table to its `navigator-orchestrator.toml`:

```toml
[ace]
task         = "ticket-routing"
playbook     = "ace/playbook.yaml"
adapter      = "ace/dataset.py"      # defines examples(root) -> iterable of ace-example/1
agents       = "ace/agents"          # generator.yaml, evaluator.yaml, curator.yaml (for train)
prompts      = "ace/prompts"         # <id>/<version>.md, as everywhere else
runs         = "ace/runs"            # where immutable run directories are written
answer_field = "choice"              # the field the human answer and the generator share
seed         = 7
holdout      = 0.25
model        = "fake:local"          # default for agents that do not name one
fakes        = "ace/fakes.json"      # scripted answers for fake: models, keyed by role and example

# training (`ace train`) and the promotion check
epochs         = 1
batch_size     = 4       # examples per curator call; deltas apply after each batch
dedup          = 0.6     # token Jaccard at or above which a new rule is a duplicate
min_scope_n    = 3       # scopes with fewer holdout examples are not checked on their own
max_scope_drop = 0.1     # the most a checked scope's holdout agreement may fall
min_examples   = 0       # data floor: below it a run is report-only
min_disagreed  = 0
```

Every path is relative to the project root. Adding ACE to a workflow is adding
files; there is no install step.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import yaml

ROLES = ("generator", "evaluator")
#: Loaded when its file exists; `ace train` requires it, `ace eval` ignores it.
OPTIONAL_ROLES = ("curator",)


class AceConfigError(ValueError):
    """The project's ACE configuration is missing or wrong."""


@dataclass(frozen=True, slots=True)
class AgentConfig:
    role: str
    prompt: str
    model: str | None = None
    temperature: float | None = None
    output_schema: Mapping[str, Any] | None = None
    output_schema_path: Path | None = None
    #: The model accepts pictures; examples' images are attached to its prompt (A5).
    images: bool = False


@dataclass(frozen=True, slots=True)
class AceConfig:
    root: Path
    task: str
    playbook: Path
    adapter: Path
    agents_dir: Path
    prompts_dir: Path
    runs_dir: Path
    answer_field: str
    seed: int = 7
    holdout: float = 0.25
    model: str | None = None
    fakes: Path | None = None
    epochs: int = 1
    batch_size: int = 4
    dedup: float = 0.6
    min_scope_n: int = 3
    max_scope_drop: float = 0.1
    min_examples: int = 0
    min_disagreed: int = 0
    agents: Mapping[str, AgentConfig] = field(default_factory=dict)

    def policy(self) -> dict[str, Any]:
        """The promotion thresholds, recorded in every training run."""
        return {
            "min_scope_n": self.min_scope_n,
            "max_scope_drop": self.max_scope_drop,
            "min_examples": self.min_examples,
            "min_disagreed": self.min_disagreed,
        }

    def rel(self, path: Path) -> str:
        """A project-relative POSIX path for the ledger (never an absolute path)."""
        try:
            return path.resolve().relative_to(self.root.resolve()).as_posix()
        except ValueError:
            return path.name

    def model_for(self, role: str) -> str:
        agent = self.agents[role]
        return agent.model or self.model or "fake:local"


def _path(root: Path, raw: Mapping[str, Any], key: str, default: str | None = None) -> Path:
    value = raw.get(key, default)
    if not isinstance(value, str) or not value:
        raise AceConfigError(f"[ace] {key} must be a path relative to the project")
    return (root / value).resolve()


def _count(raw: Mapping[str, Any], key: str, default: int, minimum: int) -> int:
    value = raw.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise AceConfigError(f"[ace] {key} must be an integer >= {minimum}")
    return value


def _fraction(raw: Mapping[str, Any], key: str, default: float) -> float:
    value = raw.get(key, default)
    if not isinstance(value, int | float) or isinstance(value, bool) or not 0 <= value <= 1:
        raise AceConfigError(f"[ace] {key} must be a fraction in [0, 1]")
    return float(value)


def parse_ace(root: Path, raw: Mapping[str, Any] | None) -> AceConfig:
    """Interpret a project's raw `[ace]` table."""
    if raw is None:
        raise AceConfigError("this project has no [ace] table in navigator-orchestrator.toml")
    task = raw.get("task")
    if not isinstance(task, str) or not task:
        raise AceConfigError("[ace] task is required")
    answer_field = raw.get("answer_field")
    if not isinstance(answer_field, str) or not answer_field:
        raise AceConfigError("[ace] answer_field is required")
    holdout = raw.get("holdout", 0.25)
    if not isinstance(holdout, int | float) or not 0 <= holdout < 1:
        raise AceConfigError("[ace] holdout must be a fraction in [0, 1)")
    seed = raw.get("seed", 7)
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise AceConfigError("[ace] seed must be an integer")
    model = raw.get("model")
    if model is not None and (not isinstance(model, str) or ":" not in model):
        raise AceConfigError("[ace] model must be '<provider>:<model-id>'")

    agents_dir = _path(root, raw, "agents", "ace/agents")
    config = AceConfig(
        root=root.resolve(),
        task=task,
        playbook=_path(root, raw, "playbook", "ace/playbook.yaml"),
        adapter=_path(root, raw, "adapter", "ace/dataset.py"),
        agents_dir=agents_dir,
        prompts_dir=_path(root, raw, "prompts", "ace/prompts"),
        runs_dir=_path(root, raw, "runs", "ace/runs"),
        answer_field=answer_field,
        seed=seed,
        holdout=float(holdout),
        model=model,
        fakes=_path(root, raw, "fakes") if raw.get("fakes") else None,
        epochs=_count(raw, "epochs", 1, 1),
        batch_size=_count(raw, "batch_size", 4, 1),
        dedup=_fraction(raw, "dedup", 0.6),
        min_scope_n=_count(raw, "min_scope_n", 3, 1),
        max_scope_drop=_fraction(raw, "max_scope_drop", 0.1),
        min_examples=_count(raw, "min_examples", 0, 0),
        min_disagreed=_count(raw, "min_disagreed", 0, 0),
    )
    agents = {role: load_agent(root, agents_dir / f"{role}.yaml", role) for role in ROLES}
    for role in OPTIONAL_ROLES:
        if (agents_dir / f"{role}.yaml").is_file():
            agents[role] = load_agent(root, agents_dir / f"{role}.yaml", role)
    return AceConfig(**{**_fields(config), "agents": agents})


def with_model(config: AceConfig, model: str) -> AceConfig:
    """Every agent on `model`, overriding the project and agent files (a live smoke run)."""
    if ":" not in model:
        raise AceConfigError("--model must be '<provider>:<model-id>'")
    agents = {
        role: AgentConfig(**{**_agent_fields(agent), "model": None})
        for role, agent in config.agents.items()
    }
    return AceConfig(**{**_fields(config), "model": model, "agents": agents})


def with_playbook(config: AceConfig, playbook: Path) -> AceConfig:
    """Score another playbook (say, a candidate from a training run) with this project."""
    if not playbook.is_file():
        raise AceConfigError(f"--playbook: no such file {playbook}")
    return AceConfig(**{**_fields(config), "playbook": playbook.resolve()})


def _agent_fields(agent: AgentConfig) -> dict[str, Any]:
    return {name: getattr(agent, name) for name in AgentConfig.__slots__}


def _fields(config: AceConfig) -> dict[str, Any]:
    return {name: getattr(config, name) for name in AceConfig.__slots__}


def _images_flag(data: Mapping[str, Any], path: Path, role: str) -> bool:
    images = data.get("images", False)
    if not isinstance(images, bool):
        raise AceConfigError(f"{path}: images must be true or false")
    if images and role == "curator":
        raise AceConfigError(f"{path}: the curator never sees examples, so it takes no images")
    return images


def load_agent(root: Path, path: Path, role: str) -> AgentConfig:
    """One agent's YAML: model, temperature, prompt ref, output schema and images."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except (OSError, yaml.YAMLError) as exc:
        raise AceConfigError(f"cannot read the {role} agent at {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise AceConfigError(f"{path}: an agent config is a mapping")
    unknown = set(data) - {"role", "model", "temperature", "prompt", "output_schema", "images"}
    if unknown:
        raise AceConfigError(f"{path}: unknown keys {sorted(unknown)}")
    if data.get("role", role) != role:
        raise AceConfigError(f"{path}: role is {data.get('role')!r}, expected {role!r}")
    prompt = data.get("prompt")
    if not isinstance(prompt, str):
        raise AceConfigError(f"{path}: prompt must be a '<id>@<version>' ref")
    temperature = data.get("temperature")
    if temperature is not None and not isinstance(temperature, int | float):
        raise AceConfigError(f"{path}: temperature must be a number")
    images = _images_flag(data, path, role)

    schema_path: Path | None = None
    schema: Mapping[str, Any] | None = None
    raw_schema = data.get("output_schema")
    if isinstance(raw_schema, str):
        schema_path = (root / raw_schema).resolve()
        try:
            schema = json.loads(schema_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise AceConfigError(f"{path}: cannot read output_schema {raw_schema}: {exc}") from exc
    elif isinstance(raw_schema, dict):
        schema = raw_schema
    elif raw_schema is not None:
        raise AceConfigError(f"{path}: output_schema is a path or an inline JSON Schema")
    if role == "generator" and schema is None:
        raise AceConfigError(f"{path}: the generator needs an output_schema")

    return AgentConfig(
        role=role,
        prompt=prompt,
        model=data.get("model"),
        temperature=float(temperature) if temperature is not None else None,
        output_schema=schema,
        output_schema_path=schema_path,
        images=images,
    )


ExamplesFn = Callable[[Path], Iterable[Mapping[str, Any]]]


def load_adapter(config: AceConfig) -> ExamplesFn:
    """Import the project's dataset adapter file and return its `examples`.

    A project is not a package, so the file is loaded by path under a private
    module name. It is the only Python a project needs for ACE.
    """
    name = f"_ace_adapter_{abs(hash(config.adapter))}"
    spec = importlib.util.spec_from_file_location(name, config.adapter)
    if spec is None or spec.loader is None:
        raise AceConfigError(f"cannot load the dataset adapter {config.adapter}")
    module: ModuleType = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise AceConfigError(
            f"the dataset adapter {config.adapter} failed to import: {exc}"
        ) from exc
    finally:
        sys.modules.pop(name, None)
    examples = getattr(module, "examples", None)
    if not callable(examples):
        raise AceConfigError(f"{config.adapter} must define examples(root) -> iterable")
    fn: ExamplesFn = examples
    return fn
