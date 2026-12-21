# Candidate playbook support-triage/ticket-triage v1 -> v2

Run `golden`. Status: **proposed**.

- holdout agreement 0.5 -> 0.75 (n=4)

Nothing is live until a human merges this playbook. Rules under a candidate scope are never selected until the scope is approved.

## Holdout agreement

| | n | agreed | rate |
|---|---|---|---|
| baseline | 4 | 2 | 0.50 |
| candidate | 4 | 3 | 0.75 |
| production (recorded) | 4 | 2 | 0.50 |

| scope | n | baseline | candidate |
|---|---|---|---|
| global | 4 | 0.50 | 0.75 |
| integrations | 1 | 1.00 | 1.00 |
| mobile | 2 | 0.50 | 0.50 |
| payments | 1 | 0.00 | 1.00 |
| payments-chargebacks | 1 | 0.00 | 1.00 |

## New scopes (candidate: each needs your approval)

- `sign-in` under `global` when `{"signals": {"contains": "login"}}`: Tickets about signing in, on any surface

## Added rules

- `R-5` [integrations-security] (prefer) Send failing webhook signatures and leaked credentials to security, not integrations. Reason: the lead re-routed both to security. Helpful 1, harmful 0. Evidence: s09, s10
- `R-6` [sign-in] (prefer) Send sign-in problems to accounts, even when they happen in the mobile app. Helpful 0, harmful 0. Evidence: s15
- `R-7` [global] (prefer) Send SSO and workspace-domain setup to accounts; security handles suspected compromise. Helpful 0, harmful 0. Evidence: s16
- `R-8` [payments-chargebacks] (prefer) Send chargebacks and unauthorised-payment reports to risk, not payments. Reason: the lead re-routed every dispute to risk. Helpful 0, harmful 0. Evidence: s02, s13

## Edited rules

- `R-2` [payments] (prefer) "Send refund and invoice questions to payments." -> "Send refund and invoice questions to payments; disputes go to risk.". Evidence: s01, s02, s04, s13

## Retired rules

(none)

## Counter changes

- `R-2` helpful 0 -> 2, harmful 0 -> 2. Evidence: s01, s02, s04, s13
- `R-3` helpful 0 -> 1, harmful 0 -> 0. Evidence: s05
- `R-4` helpful 0 -> 1, harmful 0 -> 1. Evidence: s08, s09

## Dropped operations (not applied)

- e1-b3: `{"evidence": ["s03"], "kind": "check", "op": "add", "scope_id": "payments-chargebacks", "text": "Check whether the cardholder has already contacted their bank."}`: evidence must be training examples in this batch; not ['s03']
