# ADR-0038: Guardrail Scope Is an Explicit Choice

## Status

Accepted (2026-12-10). Built and unit-tested (`source/tests/test_guardrails_scope.py`). Run live in one configuration,
[LV-20](../LIVE_VALIDATION.md#lv-20-the-2026-12-release-as-an-upgrade-validate-quota-units-guardrail-scope) (generic OIDC with a Cognito user pool, Direct STS, eu-central-1, Classic
tier, 2026-12-11): the stops before any AWS call, the `gip init --from-file` proposal and a deployed list. Not
live-tested: `gip console`, the wizard's scope questions, the every-model Yes, the refusal of `account_wide: true`
together with a list, and the upgrade of a stack deployed earlier with an empty list.

## Context

[ADR-0020](0020-bedrock-guardrails-account-enforcement.md) ships an opt-in stack whose
`AWS::Bedrock::EnforcedGuardrailConfiguration` belongs to the account, one per Region. Its `ModelIncludeList`
parameter defaults to empty (`deployment/infrastructure/guardrails-enforcement.yaml:82`), and with no
`ModelEnforcement` Bedrock applies the guardrail to every model
([enforced guardrails FAQ](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-enforcements.html)).
Before this decision `gip init` asked whether to enable enforcement, and its strength and tier, and named the
include list only as an advanced profile setting; `guardrails_preflight` accepted an empty list, and
`build_guardrails_params` passed none, so a profile with guardrails on guarded every in-scope model call in the
account and Region, including workloads unrelated to this deployment. In a shared account that can block, slow or
bill a colleague's workload without warning. The include list also accepts `ALL`, which means the same.

## Decision

Option A: `gip init` proposes an include list from the models the profile configures and asks separately, default
No, whether to apply the guardrail to every model; the choice is recorded in the profile.

- Proposal: `guardrails_proposed_include_list` (`source/governed_inference_platform/cli/commands/deploy.py`)
  turns the models `compute_tracked_models` returns (selected model, tier defaults, `extra_models`) into
  foundation-model IDs, the form `models.ENFORCED_GUARDRAIL_MODEL_ID` accepts, and adds the default ChatGPT Work
  and Codex model when `allow_openai_models` is true and that pattern accepts its ID (an ID with a second dot,
  such as `openai.gpt-6.2-sol`, is left out with a note). The auth stack grants a pattern, not a list
  (`foundation-model/anthropic.*`, or `foundation-model/*` with `RestrictToAnthropicModels=false`, in
  `deployment/infrastructure/bedrock-auth-okta.yaml:271-273`), so the wizard says what the proposal leaves out.
- Record: `guardrails_account_wide` (`source/governed_inference_platform/config.py`, default false; answers
  key `guardrails.account_wide`, default false). The wizard asks after the model questions
  (`_prompt_guardrails_scope` in `source/governed_inference_platform/cli/commands/init.py`).
- Refusal: `guardrails_scope_stop`, called from `guardrails_preflight` (both in `deploy.py`) on
  every `gip deploy` path before any AWS call, and from the answers-file validation, refuses an empty list or `ALL`
  unless the record is true, and refuses true together with a list of models.

## Alternatives Considered

- Option B, a `--guardrails-account-wide` deploy flag and no wizard change: rejected. It leaves `gip init` silent
  about scope, and a flag on one command is not part of the profile that `gip init --from-file`, `gip console` and
  later deploys read.
- Changing the template default to a list: rejected. It would change direct CloudFormation deployments, which
  `gip` does not run, and no list fits every account.

## Consequences

- The template changes only in its parameter description and label: a direct CloudFormation deployment still
  guards every model, and for a non-empty list `gip deploy guardrails` passes the parameters it passed before
  (`build_guardrails_params`, `deploy.py`). `--show-commands` also prints `ModelIncludeList=` and `KmsKeyArn=`
  when unset: `aws cloudformation deploy` keeps an omitted value, while UpdateStack takes the template default.
- A profile with guardrails on and an empty list, saved by an earlier version, stops at its next
  `gip deploy guardrails` until the list is set or `guardrails_account_wide` is true; nothing deployed changes.
- An answers file with `guardrails.enabled: true` and no `model_include_list` now gets the proposed list, so a
  pipeline that relied on the empty default narrows the guardrail to that list unless it sets `account_wide: true`.
  That list follows the installed version's model defaults, so an upgrade of `gip` can change it with no change
  to the file; a list written into the file pins it.
- Checked live: a foundation-model entry covered calls through `eu.` and `global.` cross-Region inference
  profiles, with Claude Sonnet 5 in eu-central-1 and the Classic tier
  ([LV-20](../LIVE_VALIDATION.md#lv-20-the-2026-12-release-as-an-upgrade-validate-quota-units-guardrail-scope)). Not checked live:
  other source Regions, the Standard tier, application inference profiles, and OpenAI Responses API coverage
  ([GUARDRAILS.md](../GUARDRAILS.md)).
