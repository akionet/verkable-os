"""The ACE agents: generator, evaluator and curator calls through `ctx.ai` (ACE-001 A2, A3).

Each agent is a YAML config (model, temperature, prompt ref, output schema)
called through `ModelAccess` with its output schema, so every provider's
structured-output path is LangChain's, not ours. The prompts are ordinary
versioned prompts; the values handed to them are fixed here:

- generator: `inputs` (the example's inputs as JSON) and `rules` (the selected
  playbook rules as a bullet list, or "(none)");
- evaluator: those plus `output` (the generator's answer), `human` (the human's
  answer) and `original` (the production recommendation, or null);
- curator: `reflections` (one mini-batch of training reflections), `playbook`
  (the scopes and the live rules that bear on them) and `facts` (the fact names
  and values seen in the batch, for scope predicates).

On `fake:` with a project `fakes` file, the model is a scripted stand-in that
returns the recorded answer for (role, key): the example id for the generator
and evaluator, the batch key (`e1-b1`) for the curator. A recorded answer may
depend on the rules the prompt shows:

    {"$default": {...}, "$variants": [{"shown": ["R-9"], "answer": {...}}]}

returns the first variant whose rule ids all appear in the prompt as `[R-9]`,
else the default. That is how a hermetic run sees a new rule change an answer.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import Runnable, RunnableLambda

from navigator_orchestrator.ace.config import AceConfig, AgentConfig
from navigator_orchestrator.ace.dataset import Example, canonical
from navigator_orchestrator.ace.playbook import Rule
from navigator_orchestrator.engine.deps import Deps
from navigator_orchestrator.engine.prompts import PromptRegistry
from navigator_orchestrator.sdk.composition import build_deps
from navigator_orchestrator.sdk.context import ModelAccess

_SCHEMA_DIR = Path(__file__).parent / "schema"
_REFLECTION = _SCHEMA_DIR / "ace-reflection.v1.schema.json"
_CURATION = _SCHEMA_DIR / "ace-curation.v1.schema.json"

#: Builds the chat model for one call. Tests inject their own.
ClientFactory = Callable[[str, AgentConfig, Example], BaseChatModel | Any]


class AgentError(RuntimeError):
    """One agent call failed; the runner records it as that example's outcome."""


@cache
def reflection_schema() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(_REFLECTION.read_text(encoding="utf-8"))
    return loaded


@cache
def curation_schema() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(_CURATION.read_text(encoding="utf-8"))
    return loaded


def render_rules(rules: Sequence[Rule]) -> str:
    if not rules:
        return "(none)"
    return "\n".join(f"- [{r.id}] ({r.kind}) {r.text}" for r in rules)


def pretty(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2)


class ScriptedChatModel:
    """A `fake:` stand-in that returns one recorded structured answer."""

    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.model_name = "fake:scripted"

    def bind(self, **_: Any) -> ScriptedChatModel:
        return self

    def with_structured_output(self, _schema: Any, **_: Any) -> Runnable[Any, Any]:
        answer = self.answer

        def reply(messages: Any) -> Any:
            if isinstance(answer, Exception):
                raise answer
            return resolve_scripted(answer, messages)

        return RunnableLambda(reply)


def _prompt_text(messages: Any) -> str:
    if isinstance(messages, list | tuple):
        return "\n".join(str(getattr(m, "content", m)) for m in messages)
    return str(getattr(messages, "content", messages))


def resolve_scripted(answer: Any, messages: Any) -> Any:
    """Pick a recorded answer, honouring `$variants` keyed by the rules shown."""
    if not (isinstance(answer, dict) and "$default" in answer):
        return answer
    text = _prompt_text(messages)
    for variant in answer.get("$variants", []):
        if all(f"[{rule_id}]" in text for rule_id in variant["shown"]):
            return variant["answer"]
    return answer["$default"]


def load_fakes(config: AceConfig) -> Mapping[str, Mapping[str, Any]]:
    if config.fakes is None:
        return {}
    try:
        data = json.loads(config.fakes.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise AgentError(f"cannot read fakes {config.fakes}: {exc}") from exc
    if not isinstance(data, dict):
        raise AgentError(f"{config.fakes}: expected {{role: {{example_id: answer}}}}")
    return data


def default_factory(config: AceConfig) -> ClientFactory:
    fakes = load_fakes(config)
    clients: dict[str, BaseChatModel] = {}

    def build(role: str, agent: AgentConfig, example: Example) -> Any:
        model = config.model_for(role)
        if model.startswith("fake:") and fakes:
            recorded = fakes.get(role, {})
            if example.id not in recorded:
                return ScriptedChatModel(AgentError(f"no scripted {role} answer for {example.id}"))
            return ScriptedChatModel(recorded[example.id])
        # Through the composition root, once per model: temperature is applied per
        # call by ModelAccess, so one client serves every example.
        if model not in clients:
            clients[model] = build_deps(model).llm
        return clients[model]

    return build


@dataclass(slots=True)
class Agents:
    config: AceConfig
    prompts: PromptRegistry
    factory: ClientFactory

    def prompt_sha256(self, role: str) -> str:
        from navigator_orchestrator.ace.dataset import sha256_text  # noqa: PLC0415

        return sha256_text(self.prompts.load(self.config.agents[role].prompt).template)

    async def _call(self, role: str, example: Example, values: Mapping[str, str]) -> Any:
        agent = self.config.agents[role]
        schema = {
            "generator": agent.output_schema,
            "evaluator": reflection_schema(),
            "curator": curation_schema(),
        }[role]
        client = self.factory(role, agent, example)
        access = ModelAccess(Deps(llm=client), output_schema=dict(schema or {}))
        rendered = self.prompts.load(agent.prompt).render(**values)
        try:
            answer = await access.ask(rendered, temperature=agent.temperature)
        except Exception as exc:  # any provider or parse failure is this example's outcome
            raise AgentError(f"{role}: {type(exc).__name__}: {exc}") from exc
        if hasattr(answer, "model_dump"):
            answer = answer.model_dump()
        if not isinstance(answer, dict):
            raise AgentError(f"{role}: expected a JSON object, got {type(answer).__name__}")
        problems = sorted(
            Draft202012Validator(dict(schema or {})).iter_errors(answer), key=lambda e: e.json_path
        )
        if problems:
            raise AgentError(f"{role}: {problems[0].json_path}: {problems[0].message}")
        return answer

    async def generate(self, example: Example, rules: Sequence[Rule]) -> dict[str, Any]:
        values = {"inputs": pretty(example.inputs), "rules": render_rules(rules)}
        answer: dict[str, Any] = await self._call("generator", example, values)
        if self.config.answer_field not in answer:
            raise AgentError(f"generator: answer has no {self.config.answer_field!r}")
        return answer

    async def evaluate(
        self, example: Example, rules: Sequence[Rule], output: Mapping[str, Any]
    ) -> dict[str, Any]:
        values = {
            "inputs": pretty(example.inputs),
            "rules": render_rules(rules),
            "output": pretty(output),
            "human": pretty(example.human),
            "original": pretty(example.original),
        }
        reflection: dict[str, Any] = await self._call("evaluator", example, values)
        shown = {r.id for r in rules}
        stray = [t["rule_id"] for t in reflection["rule_tags"] if t["rule_id"] not in shown]
        if stray:
            raise AgentError(f"evaluator: tagged rules that were not shown: {stray}")
        return reflection

    async def curate(self, batch_key: str, values: Mapping[str, str]) -> dict[str, Any]:
        """The curator's proposed operations for one mini-batch (checked later, one by one)."""
        anchor = Example(id=batch_key, inputs={}, facts={}, human={})
        curation: dict[str, Any] = await self._call("curator", anchor, values)
        return curation


__all__ = [
    "AgentError",
    "Agents",
    "ClientFactory",
    "ScriptedChatModel",
    "canonical",
    "default_factory",
]
