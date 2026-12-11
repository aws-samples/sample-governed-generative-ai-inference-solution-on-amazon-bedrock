# ADR-0012: Operating decisions for the hardening pass

Status: Accepted · Date: 2026-07-08

## Context

The hardening pass is a full-depth audit across the platform: pain-gap
analysis, implementation elegance versus official AWS guidance, provider
pluggability, AgentCore capability build-out (web search rollout, user and
organizational memory), and `bedrock-mantle` endpoint governance. Five
questions had no obvious answer. For each, the strongest case for every
option was written down, then attacked, together with the conditions that
would flip the choice. This ADR records the outcomes and the design
principles they introduced.

## Decision 1 — Live AWS validation: static checks by default, live proof for a named list

Static validation cannot see where the hardening work is new: AgentCore
CloudFormation resource types carry cfn-lint suppressions
(`bedrock-agentcore-gateway.yaml` E3002) because schemas lag, and
failure-posture tests need a deployed stack. Deploying every change on its own
runs into default VPC and Elastic IP quotas (about four concurrent deployments
per account). Therefore changes are validated statically by default, and a
named list that needs live proof (gateway authorization, memory,
inference-profile attribution, Mantle parity, failure injection) is deployed
one at a time into a single sandbox account, under a dedicated stack-name
prefix and tag. Experiments whose signal arrives late (cost and usage reports
lag 8–24h; memory extraction is asynchronous) are deployed first. Rejected: a
live deployment per change (quota wall, blast radius, ~10× cost for mostly
redundant signal); static-only validation (merges never-deployed templates,
defers failures to post-merge bisection).

## Decision 2 — The six OIDC auth templates stay separate; drift is caught by parity tests

The six OIDC `bedrock-auth-*.yaml` templates stay six files (`bedrock-auth-idc.yaml`
has a different auth model and is outside the comparison). Consolidation into one
conditioned template is rejected: the per-provider OIDC-provider logical IDs mean
consolidation breaks every existing customer stack on update (CFN creates before
deletes; `AWS::IAM::OIDCProvider` URLs are unique per account → `EntityAlreadyExists`
rollback), and provider-specific parameter validation degrades. A generator with
byte-stable rendering is rejected because byte stability requires reformatting
every template first, a change as large and as hard to review as the one it is
meant to prevent. Instead, a structural parity test
(`test_auth_template_parity.py`) canonicalizes all templates and deep-compares
resource skeletons, with an exception list that asserts expected per-provider values
so exceptions cannot hide new drift. Evidence this is needed and sufficient: when
the options were attacked (see Context), drift turned up already present in the
templates (`bedrock-auth-google.yaml`
missing `bedrock:CallWithBearerToken`, `ListFoundationModels`,
`ListInferenceProfiles`, and `application-inference-profile/*` ARNs;
`cloudwatch:namespace` condition present in only 2 of 7 templates), while the one
feature with a parameterized cross-template test (`RestrictToAnthropicModels`)
shows perfect parity. Flip condition: exception list exceeding ~15 entries signals
genuine divergence; revisit then.

## Decision 3 — Forward-only history

During the hardening pass every merge was a no-fast-forward merge commit, so a
revert was `git revert -m 1` and needed no force-push. History was never
rewritten or force-pushed.

## Decision 4 — Memory ships opt-in with graduated modes; the telemetry principle gains a second clause

AgentCore Memory stores conversation-derived content, which the metadata-only
telemetry posture (ADR-0005 lineage) does not cover. Verified facts shaping the
decision: raw-event retention floor is 3 days (`eventExpiryDuration` minimum;
CreateMemory API), `DeleteEvent` permits earlier deletion, extraction is async with
completion events streamable to Kinesis, and erasure is enumerate-and-delete
(`ListActors`/`BatchDeleteMemoryRecords` — no single purge API). Decision: memory is
a separate opt-in stack, default mode `extracted-only` (raw events retained at most
3 days and deleted after extraction; only extracted facts/preferences/summaries
persist), org memory (`/org/`, curated writes) and user memory (`/users/{actorId}/`)
independently enableable, KMS-CMK encrypted, region-pinnable, with
`gip memory forget-user` and an offboarding runbook shipping in the same release.
Two hard gates: the gateway per-user authorization fix (`HARDENING_REVIEW.md`
finding #5) lands first (actorId must derive from the validated JWT, never a tool
argument), and erasure tooling ships with the feature, not after. The design
principle is restated in two clauses: telemetry stays metadata-only
unconditionally; content-bearing features are opt-in, isolated, and erasable.
Rejected: shipping memory as an unsupported example (publishes ungoverned content
storage while claiming a clean core); org-memory-only (gives up parity with the
per-user memory of Anthropic's own Claude apps, such as claude.ai, without
reducing the data protection impact assessment work).

## Decision 5 — Mantle governance parity is a design principle, not a feature

`bedrock-mantle.{region}.api.aws` is a second inference front door (OpenAI Responses/
Chat Completions + Anthropic Messages APIs, own quota set, Projects/Workspaces
attribution). The platform's metering reads bedrock-runtime invocation logs and its
bypass detection joins CloudTrail against OTEL; whether Mantle traffic is visible to
either is unverified. Design principle: no endpoint reachable by governed
credentials may be invisible to metering. The hardening pass either extends
metering to Mantle or scopes IAM to fail closed until it can, decided by live
evidence, not assumption.

The Mantle change chose the fail-closed branch: every governed Bedrock credential
policy now includes an explicit `Deny` on `bedrock-mantle:*`
(`DenyBedrockMantleEndpoint`). This remains in place until Mantle has invocation
logging / attribution parity or another metering source that satisfies the
principle.

## Consequences

- Live proof is centralized and sequential.
- The dedicated prefix and tag are the only mutable surface in the sandbox.
- Design principle: every decision, accepted or rejected, produces or updates an ADR.
- A dedicated demo account remains a follow-up; until then isolation rests on
  the prefix and tag rules rather than on an account boundary.
