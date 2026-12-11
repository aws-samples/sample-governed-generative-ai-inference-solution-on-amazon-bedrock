# ADR-0031: Defer live AWS validation and ledger the gap

Status: Accepted (recorded retroactively 2026-07-29; decision made 2026-07-13 by the repository owner, its maintainer)

Progress note (2026-08-14): the deferred plan has now been substantially
executed in a fresh Cognito OIDC sandbox, including all-stack deployment and
multiple positive and resolved-negative runtime findings. This ADR is not
superseded: LV-1 billing readback remains payer-blocked, LV-3 passed
independently, LV-13 is superseded by exact upstream contract ownership, Okta coverage remains open, and the LV-17
terminal sweep is pending. The current ledger is
[LIVE_VALIDATION.md](../LIVE_VALIDATION.md).

## Context

Before the hardening pass closed, a live-validation plan listed the runtime
claims that only real AWS behavior can prove. On 2026-07-13 the repository owner chose
**"Defer and ledger"**: the plan became an execution backlog, not evidence.
At the time the decision was recorded only in that plan and not in an ADR,
although every decision here, accepted or rejected, gets one. This ADR
repairs the record.

## Decision

Defer the live validations and ship on local gates (pytest, go test, cfn-lint,
ruff, mkdocs) plus review. Deferred items:

- AIP cost-allocation tag flow through CUR/Cost Explorer
- Mantle tripwire alarm fire/recover
- Cache-token metering fidelity (blocks metering strict mode)
- Packaged `claude -p` end-to-end inference
- Collector-kill chaos (central mode)
- Quota-API-kill chaos (fail-closed issuance)
- Terminal sandbox sweep

One more item, the CloudWatch `ModelId` dimension for AIPs, was completed read-only after
the hardening pass closed, on 2026-07-14.

## Alternatives considered

1. **Execute the plan before the hardening pass closed** — not taken; estimated
   ~1 elapsed day over 2–3 calendar days and ~$5–10, with several changes to a
   shared sandbox that each needed the repository owner's confirmation.

## Consequences

- **All runtime claims rest on local gates.** Every "enforced / metered /
  alarmed" statement is grade B (locally gated) or C (assumption-bearing), not
  A (live-proven), until a run in [LIVE_VALIDATION.md](../LIVE_VALIDATION.md)
  proves it.
- The backlog remains open for the residual items listed in the progress note.

## Evidence

- Current ledger and the runs since: [LIVE_VALIDATION.md](../LIVE_VALIDATION.md).
- Open gaps: [OPEN_ITEMS.md](../OPEN_ITEMS.md).
