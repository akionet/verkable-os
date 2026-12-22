# ACE: offline context engineering

ACE learns a **playbook** from the gap between what an agent recommended and what
a human finally decided. A playbook is not a fine-tune: it is a versioned YAML file
of short rules (optional context), each owned by a **scope** that says which cases
it applies to. At run time, only the rules whose scopes match the case in front of
the agent are selected and added to its prompt.

Training is a separate, offline job. It never changes a live playbook: it writes a
**candidate** and a reviewable **diff** into an immutable run directory, and a
human promotes the candidate in a reviewed change.

The reference project is [`workflows/ace-support-triage/`](../workflows/ace-support-triage/):
support-ticket routing, all synthetic, runnable offline for free.

## Concepts

| Term | Meaning |
|---|---|
| Example | One decided case: what the agent saw (`inputs`), the facts used for scoping, the production answer (`original`) and the human's answer (`human`). Contract `verkable.ace-example/1`. |
| Facts | Small typed attributes of an example (`area: payments`, `signals: [chargeback]`). Scopes match on these, never on free text. |
| Scope | A named set of cases defined by a data-only predicate over facts, with a parent. `global` is the root and always applies. A scope applies only when its whole ancestry matches. |
| Rule | One item of optional context: `kind` (prefer, avoid, check, context), `text`, `reason`, `status` (candidate, active, retired), helpful and harmful counts, and evidence (example ids). Rules are retired, never deleted. |
| Generator | Replays the production agent on an example's inputs plus the selected rules. |
| Evaluator | Compares the generator's answer with the human's. It explains the difference, proposes lessons with a suggested scope, and tags each rule it was shown as helpful, harmful or neutral. |
| Curator | Turns a mini-batch of reflections into **delta operations** on the playbook. It never rewrites the playbook. |
| Run | One immutable directory of everything a job used and produced. Contract `verkable.ace-run/1`. |

## Add ACE to a workflow in five pieces

A workflow project is a directory with `navigator-orchestrator.toml`. ACE is
adding files to it; there is no install step. Copy the reference project and
change these:

1. **The `[ace]` table** in `navigator-orchestrator.toml`:

   ```toml
   [ace]
   task         = "ticket-triage"
   playbook     = "ace/playbook.yaml"
   adapter      = "ace/dataset.py"
   agents       = "ace/agents"
   prompts      = "ace/prompts"
   runs         = "ace/runs"
   answer_field = "team"          # the field the human answer and the generator share
   seed         = 7
   holdout      = 0.25
   model        = "fake:local"
   fakes        = "ace/fakes.json"

   epochs         = 1
   batch_size     = 4
   dedup          = 0.6           # token Jaccard at or above which a new rule is a duplicate
   min_scope_n    = 3
   max_scope_drop = 0.1
   min_examples   = 20            # the data floor: below it, a run is report-only
   min_disagreed  = 5
   ```

2. **The dataset adapter**, `ace/dataset.py`: the only Python. It defines
   `examples(root)`, yielding one dict per decided case with `id`, `inputs`, `facts`,
   `original`, `human` and `sources` (each `{path, sha256}` as recorded when the
   human decided). An example that fails the contract, repeats an id, or whose
   source no longer hashes to the recorded value is **excluded and listed**, never
   trained on.

3. **Three agent files**, `ace/agents/{generator,evaluator,curator}.yaml`:

   ```yaml
   role: generator
   prompt: triage-ticket@1
   output_schema: ace/schemas/triage.json   # required for the generator: the task's answer shape
   model: anthropic:<model-id>              # optional; defaults to [ace] model
   temperature: 0                           # optional; see the note on Claude below
   ```

   The evaluator and curator answer in fixed shapes the harness owns
   (`ace-reflection.v1`, `ace-curation.v1`), so they need no output schema.
   `ace eval` doesn't need the curator; `ace train` does.

4. **Three versioned prompts**, `ace/prompts/<id>/<version>.md`, whose inputs are
   fixed by the harness:

   | Agent | Inputs |
   |---|---|
   | generator | `inputs`, `rules` |
   | evaluator | `inputs`, `rules`, `output`, `human`, `original` |
   | curator | `reflections`, `playbook`, `facts` |

   Tell the generator the rules are optional guidance the case in front of it may
   override.

5. **A seed playbook**, `ace/playbook.yaml`: your starting taxonomy of scopes (and
   any rules you already believe), version 0 or 1. Check it with `ace validate`.

For hermetic tests, add `ace/fakes.json` and pin a golden run (see "Testing" below).

### When the human judged a picture

If the human decided by looking at something (a product photo, a screenshot, a
scan), the model should see it too. Add `images` to each example, verified like
`sources`:

```python
yield {
    "id": "case-12",
    "inputs": {...},
    ...
    "images": [{"path": "data/photos/case-12.jpg", "sha256": "<as recorded>"}],
}
```

and say `images: true` in `generator.yaml` and `evaluator.yaml`, for models that
accept images. The pictures are sent after the prompt as LangChain's standard image
blocks, which each provider adapter translates.

- JPEG, PNG, WebP and GIF, by file extension. Any other type, a missing file or a
  changed hash excludes the example, which is listed.
- If any example has images and the generator or evaluator doesn't say
  `images: true`, the run stops before its first call. A model is never judged
  without the picture the human saw.
- An image is re-hashed when it is read, so a file swapped mid-run fails that
  example.
- The ledger records each image's sha256 (`images_sha256`), never its bytes or
  path. Text-only projects' ledgers are unchanged.
- The curator never sees examples, so it takes no images.
- In `fakes.json`, a variant can say `"images": true` to answer only when a
  picture arrived, which is how a hermetic test proves it reached the model.

## Commands

```bash
navigator-orchestrator ace validate ace/playbook.yaml
navigator-orchestrator ace select --playbook ace/playbook.yaml --facts '{"area": "payments"}'
navigator-orchestrator ace eval  --project . [--seed N] [--limit N] [--no-reflect] [--model P:M]
navigator-orchestrator ace train --project . [--epochs N] [--batch-size N] [--seed N] [--model P:M]
navigator-orchestrator ace promote --check --run ace/runs/<id>
```

Exit codes follow the rest of the CLI: 2 means the configuration or the input is
wrong and nothing ran. `promote --check` exits 0 only when the candidate is
`proposed`, so it can gate a pull request.

## What training does

1. Load the examples, verify their source hashes, and split them, seeded and
   stratified by whether production agreed with the human. Disagreements are the
   signal, so the holdout always gets its share of them.
2. **Baseline:** the generator answers every holdout example with the current
   playbook.
3. For each epoch, in seeded order, in mini-batches of `batch_size` training
   examples: generate, reflect, then curate. After each batch the operations are
   applied, and the next batch is generated with the result.
4. **Candidate:** the generator answers the holdout again with the new playbook.
5. **Check:** the run is marked `proposed`, `rejected` or `report-only`.

Holdout examples never reach the evaluator or the curator, and an operation that
cites one as evidence is dropped.

### Delta operations

| Operation | Effect |
|---|---|
| `add` | A new active rule in an existing scope (ids continue `R-<n>`). A near-duplicate of a live rule in the same scope instead adds its evidence and one helpful count to that rule. |
| `edit` | Changes a live rule's text, kind or reason. |
| `retire` | Marks a live rule retired, with a reason. It stays in the file. |
| `merge` | Keeps the first rule, sums the counts and evidence of the others, and retires them. All must share a scope. |
| `propose_scope` | Adds a scope with `status: candidate`. Its rules are **never selected** until a human approves the scope by making it active. |
| `tag` | Counts one helpful or harmful judgement. Made by the harness from the evaluator's tags; tags proposed by the curator are dropped. |

Every operation cites evidence. It is applied on its own and all or nothing: it
must match `verkable.ace-delta/1`, cite only training examples from its batch,
make sense against the playbook as it stands, and leave a valid playbook.
Otherwise it is dropped, with its reason recorded in the trace and in `diff.md`.

### The promotion check

| Status | When |
|---|---|
| `rejected` | Holdout agreement fell below the baseline, or a scope with at least `min_scope_n` holdout examples fell by more than `max_scope_drop`. |
| `report-only` | Below the data floor (`min_examples`, `min_disagreed`), the holdout is empty, or the candidate changes nothing. |
| `proposed` | Otherwise. Worth a human's review; still not live. |

`ace promote --check` re-verifies every file's hash in the run and recomputes the
decision under the policy **recorded in the run**, so loosening the project's
thresholds afterwards cannot promote an old candidate.

**Promotion is always human.** Copy `playbook.candidate.yaml` over the live
playbook in a pull request whose description includes `diff.md`, and merge it
after review. To approve a candidate scope, change its status to `active` in that
change.

## Reading a run

`ace/runs/<run-id>/` is written once, atomically, and never overwritten.

| File | What it holds |
|---|---|
| `run.json` | The manifest: harness version, seed, models, prompt and schema hashes, dataset counts, training settings, policy, candidate version and status, and the sha256 of every other file. |
| `dataset.json` | Every example id with its input hash, split and stratum, plus every excluded example and why. |
| `trace.jsonl` | One line per example per phase (`baseline`, `train`, `candidate`): the scopes and rules selected, the answer, agreement, and the reflection. Plus one `curate` line per batch, listing every operation and its outcome (`applied`, `dedup`, `dropped` with detail). |
| `metrics.json` | Holdout agreement for the baseline, the candidate and the recorded production answers, per scope and overall; training counts; and the promotion decision. |
| `playbook.yaml` | The playbook the run started from. |
| `playbook.candidate.yaml` | The candidate (version +1, `promoted_from_run`). Train runs only. |
| `diff.md` | The review document: status and reasons, agreement tables, new scopes, added, edited and retired rules, counter changes and dropped operations, each with its evidence. Train runs only. |
| `prompts/` | The exact prompts used. |

`verify_run` (and `promote --check`) reports any file whose bytes changed after
the run was written. A run doubles as a changelog entry: what changed, with which
prompts, models and inputs.

## Testing

- **Hermetic by default.** With a `fake:` model and a `fakes` file, every agent
  returns a scripted answer: keyed by example id for the generator and evaluator,
  and by batch key (`e1-b1`, `e1-b2`, ...) for the curator. A run is byte-for-byte
  reproducible.
- **Answers that depend on the playbook.** A scripted answer may vary with the
  rules the prompt shows, so a hermetic run can show a learnt rule changing an
  answer:

  ```json
  {"$default": {"team": "payments"},
   "$variants": [{"shown": ["R-8"], "answer": {"team": "risk"}}]}
  ```

- **Golden runs.** Every ACE project under `workflows/` pins one training run under
  `ace/golden/` (candidate, diff, metrics), and `tests/test_ace_projects.py` checks
  them byte for byte. After a deliberate change, run
  `ACE_UPDATE_GOLDEN=1 uv run pytest tests/test_ace_projects.py`, and review the
  golden diff like code: it is the curator's behaviour.
- **Live smoke (opt-in, never in CI).** `--model provider:model-id` puts every agent
  on that model and bypasses the fakes. For example:
  `ace eval --project . --model anthropic:<model-id> --limit 3 --no-reflect`
  (the reference project's `make ace-smoke MODEL=...`).

## Pitfalls

- **Label leakage.** The generator sees `inputs` and rules, never the human's
  answer. Don't put the human's answer, or anything derived from it, into `inputs`
  in your adapter, or the generator learns nothing and the scores lie.
- **Temperature on Claude.** Agent `temperature` is passed per call. Current Claude
  models reject it, so leave `temperature` unset for agents on Claude.
- **Replay the real agent.** The generator should use the same model as the agent
  in production, or the playbook is tuned for a different model than the one that
  uses it. `xai`, `anthropic`, `bedrock` and `vertex` are available
  ([providers](providers.md)).
- **Small data.** With few decided cases, holdout scores swing on one example. Set
  `min_examples` and `min_disagreed` so that thin runs are report-only.
- **Facts, not text.** Scopes should match on facts your adapter extracts
  deterministically. Then which rules apply to a case is explainable, and stable
  across prompt edits.

## Comparing playbooks on a fixed test set

A random holdout moves with the data and the seed, so two runs aren't scored on the
same examples. To compare playbooks (say, ones trained on different subsets of the
data), or to re-check one after a model changes, name the test examples in advance:

```bash
# test-set.txt: one example id per line (# starts a comment), or a JSON list
navigator-orchestrator ace train --test-set test-set.txt          # never trained on
navigator-orchestrator ace eval  --test-set test-set.txt          # the current playbook
navigator-orchestrator ace eval  --test-set test-set.txt --playbook runs/<id>/playbook.candidate.yaml
```

- The test set is the whole holdout. `ace train` never shows those examples to the
  evaluator or the curator, and the promotion check is scored on them.
- `ace eval --test-set` runs only those examples. `metrics.json` gains `test`: its size,
  the sha256 of its sorted ids, and `answers`, a table of each human answer against
  each generator answer, for scoring where some mistakes cost more than others.
- A listed id that is missing from the dataset, or excluded (a tampered source, say),
  stops the run before any model call, naming each one. A test set never shrinks
  silently, because a smaller test set is a different test. `--limit` can't be combined
  with it, for the same reason.
- Keep the list under version control, and keep its examples out of every other
  training run.
