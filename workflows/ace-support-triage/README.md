# ACE reference project: support-ticket triage

A help desk's router sends each ticket to a team (payments, risk, mobile,
integrations, security, accounts), and a human lead sometimes re-routes it.
This project uses ACE, the harness's offline context-engineering loop, to learn a
**playbook**: short rules, each owned by a **scope** (`payments-chargebacks`,
`integrations-security`), that would have led the router to the lead's answer.

Everything here is synthetic, and it runs offline on scripted `fake:` answers,
so `make ace-train` is free and gives the same bytes every time.

```bash
make ace-validate   # the seed playbook is valid
make ace-eval       # baseline on the holdout
make ace-train      # a candidate playbook + diff.md under ace/runs/<id>/
make ace-check run=ace/runs/<id>
```

What the pinned run (`ace/golden/`) shows:

- the curator learns that signature failures and leaked keys go to **security**,
  disputes go to **risk**, and SSO set-up goes to **accounts**;
- a near-duplicate rule is counted as support, not added twice;
- it proposes a `sign-in` scope, which stays a **candidate**: its rule is not used
  until a human approves the scope, so the held-back sign-in ticket stays wrong;
- an operation citing a held-back ticket as evidence is dropped;
- holdout agreement goes from 0.50 to 0.75, so the candidate is **proposed**.
  A human promotes it by replacing `ace/playbook.yaml` in a reviewed change.

The files, and how to copy this for your own workflow: [`docs/ace.md`](../../docs/ace.md).
