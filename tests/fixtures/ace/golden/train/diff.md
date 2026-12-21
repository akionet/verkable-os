# Candidate playbook support-desk/ticket-routing v3 -> v4

Run `golden`. Status: **proposed**.

- holdout agreement 0.75 -> 1.0 (n=4)

Nothing is live until a human merges this playbook. Rules under a candidate scope are never selected until the scope is approved.

## Holdout agreement

| | n | agreed | rate |
|---|---|---|---|
| baseline | 4 | 3 | 0.75 |
| candidate | 4 | 4 | 1.00 |
| production (recorded) | 4 | 2 | 0.50 |

| scope | n | baseline | candidate |
|---|---|---|---|
| billing | 1 | 1.00 | 1.00 |
| global | 4 | 0.75 | 1.00 |
| outages | 2 | 0.50 | 1.00 |

## New scopes (candidate: each needs your approval)

- `sales` under `global` when `{"area": "sales"}`: Sales tickets

## Added rules

- `R-9` [outages] (prefer) When a ticket reports an outage, route it to on-call even if it reads as a technical question. Reason: the human moved an outage report from technical to on-call. Helpful 1, harmful 0. Evidence: t05
- `R-10` [sales] (prefer) Route quote and upgrade requests to sales, not billing. Helpful 0, harmful 0. Evidence: t11

## Edited rules

- `R-2` [billing] (prefer) "Route invoice questions to the billing queue, not general support." -> "Route invoice and refund questions to the billing queue, not general support or sales.". Evidence: t02, t08, t09

## Retired rules

(none)

## Counter changes

- `R-2` helpful 6 -> 8, harmful 1 -> 1. Evidence: t02, t08, t09
- `R-3` helpful 3 -> 4, harmful 0 -> 0. Evidence: t01
- `R-4` helpful 5 -> 6, harmful 0 -> 0. Evidence: t09

## Dropped operations (not applied)

- e1-b1: `{"evidence": ["t05"], "op": "edit", "rule_id": "R-99", "text": "A rule that does not exist."}`: unknown rule 'R-99'
- e1-b1: `{"evidence": ["t12"], "kind": "check", "op": "add", "scope_id": "outages", "text": "Check the status page first."}`: evidence must be training examples in this batch; not ['t12']
- e1-b1: `{"evidence": ["t06"], "op": "tag", "rule_id": "R-1", "tag": "helpful"}`: tags come from the evaluator's rule tags, not curators
- e1-b2: `{"evidence": ["t08"], "op": "retire", "reason": "already gone", "rule_id": "R-5"}`: rule 'R-5' is retired
