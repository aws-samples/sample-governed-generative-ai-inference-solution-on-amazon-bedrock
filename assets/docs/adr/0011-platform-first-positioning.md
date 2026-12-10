# ADR-0011: Position the project as a governed inference platform, not a Claude Code guide

Status: Accepted · Date: 2026-07-08

## Context

The infrastructure demonstrably serves more than one harness: Claude Code and
Claude Desktop, plus OpenCode, Codex CLI, Pi, and Aider via the same
`credential_process` plug (`assets/docs/HARNESSES.md`, commit `f70b1b4`), with
two connection architectures (per-developer STS federation and the Claude apps
gateway, `assets/docs/APPS_GATEWAY.md`). Governance — SSO, USD/token budgets,
cost attribution, model allow-lists, server-side metering — is enforced below
the harness layer (IAM/STS/quota-gated issuance/invocation logs), so the
harness is genuinely pluggable. A title scoped to one harness undersells the
platform to the reader evaluating it and hides the multi-harness capability
in a subsection.

## Decision

Use platform-first framing at the entry points: the README H1 names the
governed inference platform, with a harness table up front and a dedicated
"Connecting Harnesses" section (Claude Code, Claude Desktop/Cowork, other
harnesses); mkdocs `site_name` and the docs-index intro follow.

## Alternatives considered

1. **Keep a Claude Code title, keep harnesses as a subsection** — rejected:
   misrepresents scope; the strongest differentiator (one governed endpoint,
   any harness) was buried at heading level 3.
2. **Split into a separate "platform" repo wrapping a Claude Code one** —
   rejected: doubles the maintenance surface for the same code.

## Consequences & optimizations

- Readers evaluate the platform first and pick harness sections second,
  matching how `DEPLOYMENT_PATHS.md` routes customer profiles.
- Claude Code remains the flagship, first-listed harness — the framing adds
  scope; it does not demote the first use case.

## Evidence

- Multi-harness capability: `assets/docs/HARNESSES.md`, `f70b1b4`.
- Two architectures: `assets/docs/APPS_GATEWAY.md`, `d6cae33`/`a2aa6e7`.
- Below-harness governance: `81982b2` (IAM model scoping), `f555a1b`
  (invocation-log metering), quota gate at credential issuance
  (`deployment/infrastructure/lambda-functions/quota_check/index.py`).
