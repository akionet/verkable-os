# ACE operator commands for this project. The CLI is general; these are the
# verbs an operator types. Copy this file with the project and keep the names.

NAV := uv run --project ../.. navigator-orchestrator

.DEFAULT_GOAL := help
.PHONY: help ace-validate ace-eval ace-train ace-check ace-golden ace-smoke clean

help:                ## Show these commands
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | sed 's/:.*## /\t/' | expand -t22

ace-validate:        ## Check the playbook against its contract
	@$(NAV) ace validate ace/playbook.yaml

ace-eval:            ## Baseline: score the playbook on the holdout, reflect on train
	@$(NAV) ace eval --project .

ace-train:           ## Train a candidate playbook (writes a run under ace/runs/, never the playbook)
	@$(NAV) ace train --project .

ace-check:           ## Gate before a promotion PR: make ace-check run=ace/runs/<id>
	@test -n "$(run)" || (echo "usage: make ace-check run=ace/runs/<id>"; exit 2)
	@$(NAV) ace promote --check --run $(run)

ace-golden:          ## Re-pin ace/golden/ after a deliberate change (review the diff!)
	@cd ../.. && ACE_UPDATE_GOLDEN=1 uv run pytest -q tests/test_ace_projects.py

ace-smoke:           ## Opt-in live run on 3 examples: make ace-smoke MODEL=anthropic:<model-id>
	@test -n "$(MODEL)" || (echo "usage: make ace-smoke MODEL=<provider>:<model-id>"; exit 2)
	@$(NAV) ace eval --project . --model $(MODEL) --limit 3 --no-reflect

clean:               ## Delete local runs (they are ledgers: keep the ones you promote from)
	rm -rf ace/runs
