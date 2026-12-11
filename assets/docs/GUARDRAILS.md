# Bedrock Guardrails Enforcement

This optional stack applies Amazon Bedrock Guardrails at the account-and-region level for the inference account.

> **Scope: which model calls the guardrail reaches.** The enforced guardrail configuration belongs to the AWS
> account, one per Region. Its include list (`guardrails_model_include_list`) names the foundation models it
> applies to, and every in-scope call to a listed model in that account and Region is guarded, whoever makes it.
> An empty list applies the guardrail to every in-scope model call in the account and Region, including
> workloads that have nothing to do with this deployment: in a shared account, other teams' calls get its
> blocks, its latency and its text-unit charges too.
>
> - `gip init` proposes an include list built from the models this profile configures (see
>   [Choosing the scope](#choosing-the-scope)) and asks separately, with the default No, whether to apply the
>   guardrail to every model instead. Only a Yes saves an empty list, together with `guardrails_account_wide: true`.
> - `gip deploy guardrails`, and `gip deploy` with guardrails enabled, stop before any AWS call when the list is
>   empty or holds `ALL` and the profile does not record `guardrails_account_wide: true` (`--dry-run` and
>   `--show-commands` included). `gip init --from-file` and `gip console` apply the same rule to the answers file.
> - A direct CloudFormation deployment of `guardrails-enforcement.yaml` (the console, a launch link or the AWS CLI)
>   is unchanged: `ModelIncludeList` still defaults to empty, which means every model.
>
> These checks are built and unit-tested. Run live in one configuration,
> [LV-20](LIVE_VALIDATION.md#lv-20-the-2026-12-release-as-an-upgrade-validate-quota-units-guardrail-scope) (generic OIDC with a Cognito user pool, Direct STS,
> eu-central-1, Classic tier): the stops before any AWS call with an empty list (`gip deploy guardrails`,
> `gip deploy`, `--dry-run`, `--show-commands` and `gip init --from-file`) and with `ALL`
> (`gip deploy guardrails --dry-run`), the list `gip init --from-file` proposes, and a deployed list read back
> from the service. Not live-tested: `gip console`, the wizard's scope questions, the every-model Yes, the refusal
> of `account_wide: true` together with a list, and the upgrade of a stack deployed earlier with an empty list.
> The decision is recorded in
> [ADR-0038](adr/0038-guardrail-scope-explicit-choice.md).

> **Quotas and tiers.** Guardrail usage counts against the Amazon Bedrock Guardrails quotas of the account that
> makes the call, for each guardrail that applies to it ([enforced guardrails FAQ](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-enforcements.html)),
> and those quotas are per Region: on 2026-12-10 the default content-filter rate was 200 text units per second
> in us-east-1 and 25 in many other Regions, for both tiers ([Amazon Bedrock quotas](https://docs.aws.amazon.com/general/latest/gr/bedrock.html);
> adjustable, check yours in Service Quotas). With an empty list, every caller in the account and Region draws on
> them. The Classic tier, the default, evaluates in the Region of the call. The Standard tier evaluates prompts and
> responses in other Regions of its guardrail profile's geography: they stay in that geography but can leave the
> Region ([cross-Region guardrail inference](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-cross-region.html)).
> For a data-residency profile, `gip deploy guardrails` keeps a Region on Classic when its guardrail profile would
> evaluate outside the geography. See [Safeguard tier](#safeguard-tier) and [Live Checks](#live-checks).

> **How does this relate to per-user controls?** The Bedrock service enforces the guardrail on every **in-scope model invocation** in the account and region; an empty `model_include_list` means all models. Messages are guarded comprehensively while system prompts use selective guarding. This policy is not per-user, and an in-scope client cannot opt out. For the didactic end-to-end explanation, see [How the Controls Actually Work](HOW_IT_WORKS.md#door-3-what-the-model-will-say-bedrock-guardrails).

## What It Deploys

- `deployment/infrastructure/guardrails-enforcement.yaml`
- One regional CloudFormation stack per configured Bedrock region.
- An `AWS::Bedrock::Guardrail` with harmful-content filters enabled for input and output. The default does not add a `PROMPT_ATTACK` filter.
- An immutable `AWS::Bedrock::GuardrailVersion`.
- An `AWS::Bedrock::EnforcedGuardrailConfiguration` using `Messages: COMPREHENSIVE` and `System: SELECTIVE` for Claude Code compatibility.
- A CloudWatch dashboard using metadata-only `AWS/Bedrock/Guardrails` metrics.

## Enable

Interactive:

```bash
gip init
gip deploy guardrails
```

Answers-file fields:

```yaml
guardrails:
  enabled: true
  content_filter_strength: MEDIUM  # LOW | MEDIUM | HIGH
  safeguard_tier: CLASSIC          # CLASSIC (default) | STANDARD, see "Safeguard tier"
  name: gip-guardrail             # optional
  model_include_list:              # omit it to take the list gip init proposes
    - anthropic.claude-haiku-4-5-20251001-v1:0
  account_wide: false              # true, with an empty list, applies the guardrail to every model
  kms_key_arn: null                # optional CMK for guardrail configuration
```

Profile JSON fields:

```json
{
  "guardrails_enabled": true,
  "guardrails_content_filter_strength": "MEDIUM",
  "guardrails_safeguard_tier": "CLASSIC",
  "guardrails_name": "gip-guardrail",
  "guardrails_model_include_list": ["anthropic.claude-haiku-4-5-20251001-v1:0"],
  "guardrails_account_wide": false,
  "guardrails_kms_key_arn": null
}
```

### Choosing the scope

- **What the wizard proposes.** The selected model, the tier defaults for the profile's cross-Region geography
  and any `extra_models` entries (the models the model lifecycle stack tracks), as foundation-model IDs, plus the
  default ChatGPT Work and Codex model when `allow_openai_models` is true and its ID has one dot (see below).
  `gip init` asks this after the model questions; press Enter to accept the list, or edit it. An emptied list
  takes you back to the every-model question.
- **What the proposal leaves out.** The auth stack lets users call more than the list: every Anthropic model by
  default, every Bedrock model with `restrict_to_anthropic_models: false`, and every OpenAI model on
  bedrock-runtime with `allow_openai_models: true`. A call to a model outside the list is not guarded by this
  enforcement, so add any other model your users call. An application inference profile ARN can't go in the list:
  add the foundation-model ID of the model it wraps (whether that entry also covers calls made through the
  application inference profile has not been tested).
- **Model IDs with a second dot.** The documented `IncludedModels` pattern allows one dot in a model ID
  ([ModelEnforcement](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_ModelEnforcement.html)), and
  so does the CloudFormation resource schema of `AWS::Bedrock::EnforcedGuardrailConfiguration`. To stay within
  that pattern, the wizard, `gip init --from-file` and `gip deploy guardrails` refuse an ID with a second dot, such
  as `openai.gpt-6.2-sol`. When the default ChatGPT Work and Codex model has such an ID, `gip init` leaves it out
  of the proposal with a note: in `gip`, the only way to include it is to apply the guardrail to every model, and
  whether that covers OpenAI Responses API calls has not been verified. In one direct call outside `gip`, the
  Bedrock API (`PutEnforcedGuardrailConfiguration`, eu-central-1, 2026-12-11) accepted such an ID in the include
  list ([LV-20](LIVE_VALIDATION.md#lv-20-the-2026-12-release-as-an-upgrade-validate-quota-units-guardrail-scope)).
  `openai.gpt-6.2-sol` was not tried through CloudFormation, whose early validation refused a cross-Region
  inference profile ID, which also has a second dot, on 2026-11-07. Whether such an entry guards the model's
  calls has not been tested.
- **Answers file.** With `enabled: true`, an omitted `model_include_list` takes the same proposal, and
  `gip init --from-file` prints it on the `Guardrail scope:` line, with the notes the wizard prints with it. The
  proposal follows the model defaults of the
  installed `gip` version, so after an upgrade the next `gip init --from-file` and `gip deploy` can change the
  deployed scope with no change to the answers file. Write the list into the answers file to pin it
  (`--export-answers` writes the profile's current list; profile fields that have no answers key are not in the
  export, see "Export round-trip" in the [CLI reference](CLI_REFERENCE.md)). An empty list, or `ALL`, needs
  `account_wide: true`; `account_wide: true` together with a list that names models is refused as contradictory.
  `--export-answers` writes both keys.
- **Profiles saved by an earlier version.** A profile with guardrails enabled and an empty list, which
  `gip deploy guardrails` deployed before, now stops there with a message that names both ways out: set
  `guardrails_model_include_list`, or add `"guardrails_account_wide": true` to keep every model in scope. Re-running
  `gip init` asks both questions. Nothing already deployed changes until you deploy again.

## Operating Model

```mermaid
flowchart TD
    A[Approved profile: strength, include list or recorded every-model choice, regions] --> B[gip deploy guardrails]
    B --> C{Security preflight passes?}
    C -- No --> D[Stop: correct strength, model IDs, scope choice, or regional KMS key]
    C -- Yes --> E[Deploy one CloudFormation stack per governed region]
    E --> F[Create guardrail and immutable version]
    F --> G[Attach regional account-level enforced configuration]
    G --> H{Sandbox gate in every region}
    H -- Harmless invoke succeeds and blocked prompt intervenes --> I[Approve broad rollout]
    H -- Unexpected allow, block, or stack failure --> J[Rollback: restore last approved profile/template and redeploy]
    J --> H

    K[Bedrock model invocation in governed account and region] --> L{Model included?}
    L -- Yes, or include list empty by recorded choice --> M[Security gate: comprehensive messages; selective caller-marked system content]
    L -- No --> N[Invocation bypasses this enforced configuration]
    M -- Allowed --> O[Bedrock returns model response]
    M -- Intervened --> P[Bedrock returns configured blocked message]
    M --> Q[Metadata-only Guardrails metrics and dashboard]
```

- Enforcement is regional. The CLI deploys the stack to every `allowed_bedrock_regions` entry in the same AWS partition as the profile region.
- If `allowed_bedrock_regions` is empty, guardrails uses the same all-known-Bedrock-region fallback as the auth stack to avoid leaving an IAM-allowed region unenforced.
- `guardrails_kms_key_arn` is only supported for a single-region guardrails deployment, and the key ARN must be in that region.
- Empty `model_include_list` puts every Bedrock model in that account and region in scope (for OpenAI models on the Responses API, see the note at the end of this list). `gip` deploys an empty list only when the profile records `guardrails_account_wide: true`. Use a dedicated inference account when possible.
- If you co-host unrelated Bedrock workloads, set `model_include_list` to the model IDs this deployment should govern. Use foundation-model IDs such as `anthropic.claude-haiku-4-5-20251001-v1:0`: `gip` refuses cross-Region inference profile IDs (`us.anthropic...`), which have a second dot (see [Model IDs with a second dot](#choosing-the-scope)), and a foundation-model entry also covers calls made through cross-Region inference profiles (verified for `us.` with Claude Haiku 4.5 and for `eu.` and `global.` with Claude Sonnet 5 (eu-central-1, Classic tier), [LV-20](LIVE_VALIDATION.md#lv-20-the-2026-12-release-as-an-upgrade-validate-quota-units-guardrail-scope), where the `eu.` call was an administrator's; not live-tested with the Standard tier, other source Regions or the OpenAI models). `gip init --from-file` and `gip deploy guardrails` check the format.
- Guardrail trace is not enabled by this stack. Do not enable trace for production traffic unless the response and logs are treated as sensitive data.
- `PolicyRevision` forces CloudFormation to roll out a new immutable guardrail version when policy behavior changes.
- Governed roles include `bedrock:ApplyGuardrail`, required to apply the enforced guardrail during inference.
- Mantle (`bedrock-mantle`) endpoint coverage remains unverified and is blocked separately by the `DenyBedrockMantleEndpoint` IAM policy until metering/governance parity exists (for IAM Identity Center users the permission set has to carry that deny; see the [setup guide](providers/iam-identity-center-setup.md#chatgpt-work-and-codex-openai-models)). OpenAI models on the bedrock-runtime endpoint (`AllowOpenAIModels=true`, [ADR-0037](adr/0037-openai-models-on-bedrock-runtime.md)) are not blocked. Whether account-level enforced guardrails apply to their Responses API calls has not been verified, and the model cards list Guardrails support per model and API (for example, GPT-6.1 Sol does not support Guardrails with Responses). Any Mantle use outside governed paths is surfaced by the metering stack's `MantleEndpointUsageAlarm` tripwire — see [ADR-0022](adr/0022-mantle-metering-deferred-tripwire.md) and [QUOTA_MONITORING.md](QUOTA_MONITORING.md#endpoint-scope-bedrock-runtime-only-mantle-tripwire).

## Safeguard tier

The content filters run on the Classic tier unless you opt in to the Standard tier (`safeguard_tier: STANDARD`, or the tier question in `gip init`). Classic is the default, and a profile without the setting deploys exactly the guardrail it did before.

- **What Standard adds.** More robust content filtering, broader language support (Classic supports English, French and Spanish), and better handling of code-related prompts and responses ([safeguard tiers](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-tiers.html)).
- **Cross-Region evaluation.** Standard tier requires cross-Region guardrail inference through a system-defined guardrail profile. The guardrail configuration stays in its Region, but prompts and responses can be evaluated in other Regions of the profile's geography ([cross-Region guardrail inference](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-cross-region.html)). Review this against your data-residency requirements before you opt in. For a data-residency profile (`cross_region_profile` `au`, `eu`, `jp` or `us-gov`), a guardrails Region uses Standard only when every destination of its guardrail profile stays inside the geography the model routing stays in; otherwise that Region stays on Classic. For example, with `au` and the default Regions, ap-southeast-2 uses `au.guardrail.v1:0` and ap-southeast-4, whose only profile is `apac.guardrail.v1:0`, stays on Classic.
- **Profile per Region.** `gip deploy guardrails` picks the guardrail profile for each guardrails Region from the AWS table of [supported Regions](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-cross-region-support.html), for example `us.guardrail.v1:0` in the US Regions, `eu.guardrail.v1:0` in eu-central-1 or eu-west-1, `uk.guardrail.v1:0` in eu-west-2 and `au.guardrail.v1:0` in ap-southeast-2 (which keeps evaluation in Australia). A guardrails Region without a guardrail profile, such as ca-west-1 in the default US Region list, stays on Classic and gets exactly the guardrail a Classic profile deploys. Before it deploys, `gip deploy guardrails` (and `--show-commands`) prints a table of each Region's tier, guardrail profile and destination Regions, with the reason each Classic Region fell back. It stops before deploying anything when no guardrails Region can use Standard, and `gip init --from-file` rejects the same answers. Standard tier also needs an explicit `allowed_bedrock_regions` list.
- **IAM.** Callers need `bedrock:ApplyGuardrail` on the guardrail profile in each destination Region as well as on the guardrail ([permissions](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrail-profiles-permissions.html)). The governed roles allow `guardrail-profile/*` in the account alongside `guardrail/*`, under the same `aws:RequestedRegion` condition, so redeploy the auth stack (`gip deploy auth`) before you deploy a Standard-tier guardrail. Without the guardrail-profile grant, every in-scope invocation fails with `AccessDeniedException` on `bedrock:ApplyGuardrail`, so `gip deploy guardrails` stops when the deployed auth stack's `BedrockAccessPolicy` lacks it, and warns when it can't read the policy. Any other role that invokes in-scope models in the account and Region needs `bedrock:ApplyGuardrail` on `guardrail-profile/*` too; with an empty include list (`guardrails_account_wide: true`), that is every role.
- **Regions outside your list.** A guardrail profile can evaluate in Regions that `allowed_bedrock_regions` leaves out (for example, us-east-1's US profile also uses us-east-2 and us-west-2). `gip deploy guardrails` prints a warning naming them, so you can decide whether that fits your residency requirements.
- **Changing tier.** The tier is part of the immutable version's description, so switching tiers rolls out a new guardrail version, as a `PolicyRevision` change does.

## Why Not IAM Header Enforcement

IAM `bedrock:GuardrailIdentifier` was rejected as the primary path because unsupported harnesses cannot reliably attach Bedrock guardrail headers. That policy denies requests with no guardrail context key, which would brick Claude Code/OpenCode/Codex and the Claude apps gateway. See [ADR-0020](adr/0020-bedrock-guardrails-account-enforcement.md).

## Live Checks

- Run `gip deploy guardrails --show-commands` and confirm the region list matches the intended Bedrock regions.
- Deploy to a sandbox account first; an invalid enforced configuration fails closed and can block inference in that region.
- Validate one harmless invoke and one known-blocked prompt in each region.
- Watch the generated dashboard for `Invocations`, `InvocationsIntervened`, `TextUnitCount`, and `InvocationLatency`.
- Confirm guardrail throughput headroom before broad rollout; guardrails are billed and throttled by text units, not tokens. One text unit is up to 1,000 characters ([Amazon Bedrock pricing](https://aws.amazon.com/bedrock/pricing/)). The enforced configuration guards messages comprehensively, so a coding agent that resends its conversation every turn is billed, and counted against the Guardrails text-unit quotas, for the whole history each turn ([enforced guardrails FAQ](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-enforcements.html): usage counts toward the account that makes the call). Check those quotas for each Region in Service Quotas, and pilot a long Claude Code session while you watch `TextUnitCount`.
