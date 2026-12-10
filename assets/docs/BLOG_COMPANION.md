# Coming from the AWS blog post?

This page is for readers of the AWS post
[Build a governed generative AI inference solution on Amazon Bedrock](https://aws.amazon.com/blogs/machine-learning/build-a-governed-generative-ai-inference-solution-on-amazon-bedrock/),
published on 2026-12-07. Where the post and this repository differ, or where the post leaves something out,
each section says what the post shows, what the sample does and what to do, and links the document with the
detail. Nothing on this page was run against AWS unless it cites an entry in
[LIVE_VALIDATION.md](LIVE_VALIDATION.md).

## Budgets in dollars or tokens

The post's wizard step keeps the default budget in US dollars, but its validation step sets a token limit:
`--monthly-limit 1K` means 1,000 tokens. The sample has two quota modes:

- **Cost (recommended).** `gip init` asks "How do you want to limit usage?" and offers
  "Cost-based ($ budget per user) [recommended]" first, with a default of $50 per user per month. Costs are
  estimates from published on-demand Amazon Bedrock rates.
- **Tokens.** A raw token count, which includes cache reads.

`gip quota set-user` uses cost mode when you pass `--budget` (`-b`, the same as `--monthly-cost-limit`),
`--daily-budget` or `--daily-cost-limit`, and token mode when you pass `--monthly-limit` without any of them.
With none of these flags it asks for a monthly budget in dollars (default 50) and uses cost mode. Its
enforcement defaults to `alert`, so a test of the block needs `--enforcement block`. The dollar version of the
post's command is:

```bash
poetry run gip quota set-user <email> --budget 1 --enforcement block
```

An enabled user policy replaces the group and default policies for that user: the quota check reads only
the user policy. A token override on a user whose default is $50 therefore leaves that user with a token limit
and no dollar limit, and other users keep the default. `poetry run gip quota delete user <email>` returns the user to
the group or default policies. Both commands need `enable_finegrained_quotas: true` and `gip deploy quota`, as
the post says. See [Cost-Based Enforcement](QUOTA_MONITORING.md#cost-based-enforcement-recommended) and
[Policy Precedence](QUOTA_MONITORING.md#policy-precedence).

## Claude Desktop usage and per-user budgets

The post says that the quota check runs whenever credential-process issues credentials, Claude Desktop
included, and that by default only Claude Code usage counts toward the budget. Together these mean that
Claude Desktop is checked but not counted:

- credential-process asks the quota API each time it refreshes Claude Desktop's credentials, so with `block`
  enforcement a user who is already over budget gets no new Desktop credentials at the next refresh.
- Desktop usage is not added to the user's total. Desktop telemetry is aggregate-only: the collector drops
  the user identity from Desktop events
  ([How CoWork usage is counted](COWORK_3P.md#how-cowork-usage-is-counted)).

There are two ways to count Desktop usage per user. Neither is live-tested with Claude Desktop:
LIVE_VALIDATION.md has no Desktop entry for either. Server-side metering is the only one that this sample's
live validation has seen count and block per-user usage, and that was with Codex CLI.

- **Server-side metering in `max` mode**, with Direct STS federation and `SessionNameBinding=email`. The
  metering processor reads Amazon Bedrock model invocation logs and assigns a record to a user when the
  session name is an email address and the role is in the stack's `AttributedRoles` list.
  [LV-18](LIVE_VALIDATION.md#lv-18-chatgpt-work-and-codex-on-bedrock-runtime) shows this counting and
  blocking Codex CLI usage. See
  [Server-side metering](QUOTA_MONITORING.md#server-side-metering-tamper-resistant-counts).
- **The Claude apps gateway**, which applies its own per-user spend limits on each request
  ([Gateway or credential-process](APPS_GATEWAY.md#gateway-or-credential-process)).

## Region scoping and global inference profiles

The post says that the Region condition applies to the Region a request is sent to, and that the role also
allows global cross-Region inference profiles. In the OIDC authentication templates
(`deployment/infrastructure/bedrock-auth-*.yaml`, apart from `bedrock-auth-idc.yaml`):

- `AllowBedrockInvokeRegional` allows invocation only when `aws:RequestedRegion` is in
  `AllowedBedrockRegions`. `gip init` sets that list to the destination Regions of the inference profile you
  choose; for a global profile, that is every commercial Region the sample lists.
- `AllowBedrockInvokeGlobal` allows the Region-less model ARN `arn:aws:bedrock:::foundation-model/anthropic.*`
  (`foundation-model/*` when `restrict_to_anthropic_models` is false) with no condition. Amazon Bedrock
  evaluates that ARN with `aws:RequestedRegion` set to `unspecified`
  ([global cross-Region inference](https://docs.aws.amazon.com/bedrock/latest/userguide/global-cross-region-inference.html)).
  With OpenAI models allowed, `AllowOpenAIInvokeGlobal` does the same for `openai.*`.

So the Region list limits where a call is sent, not where a `global.*` profile runs it: a global profile
called from an allowed Region can be processed in any supported commercial Region. If you need data residency,
deny global profiles with a service control policy. The statement below is the one on that AWS page, in a
complete policy document. It is not live-tested here; attach it to a sandbox organizational unit first.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "DenyGlobalCrossRegionInference",
      "Effect": "Deny",
      "Action": "bedrock:*",
      "Resource": "*",
      "Condition": {
        "StringEquals": { "aws:RequestedRegion": "unspecified" },
        "ArnLike": { "bedrock:InferenceProfileArn": "arn:aws:bedrock:*:*:inference-profile/global.*" }
      }
    }
  ]
}
```

It also blocks the generated Codex CLI configuration outside the US, which uses a global profile. The example
the post points to is SCP-1 in the [SCP library](MULTI_ACCOUNT.md#scp-library): it pairs this deny, extended to
application inference profiles, with a deny on Amazon Bedrock calls outside a Region list.
[Organization-wide enforcement](DEPLOYMENT.md#organization-wide-enforcement-optional) covers Claude Code
managed settings, which leave IAM as the boundary for models and Regions. With IAM Identity Center, the
permission set's policy applies instead
([setup guide](providers/iam-identity-center-setup.md)).

## Guardrail scope

> **Scope.** With the default empty `ModelIncludeList`, the optional guardrails stack applies its guardrail to
> calls to every model on the `bedrock-runtime` endpoint in the account and Region, including workloads
> unrelated to this sample.

The post says this too. The stack is off by default (`guardrails_enabled: false`), and
`guardrails_model_include_list` is empty by default; only a non-empty list scopes the guardrail to models.

- Use a dedicated inference account, or list the models this deployment governs in
  `guardrails_model_include_list`. Use foundation-model IDs such as
  `anthropic.claude-haiku-4-5-20251001-v1:0`: the enforced configuration rejects inference profile IDs such as
  `us.anthropic...`.
- With the Standard tier, any other role that invokes an in-scope model needs `bedrock:ApplyGuardrail` on
  `guardrail-profile/*`. With the empty list, that is every role in the account and Region.
- Whether the guardrail applies to the OpenAI Responses API calls that Codex CLI makes has not been verified.

See [Operating Model](GUARDRAILS.md#operating-model) and [Safeguard tier](GUARDRAILS.md#safeguard-tier).

## Pricing for models without a rate

The post says that server-side metering prices non-OpenAI model IDs missing from its rate table at Claude
Sonnet rates, without a warning. This version of the sample keeps Sonnet rates as the default and makes the
fallback visible. It applies to an ID that names no Claude family and is not an OpenAI model or an application
inference profile, such as an Amazon Nova, Meta Llama or Qwen ID:

- The quota monitor and the metering processor log a warning, `"event": "unknown_model_default_family"`, the
  first time a function instance prices such an ID (for up to 1,000 distinct IDs per instance), and publish
  the metric `UnknownModelPriced` in the `GIP/Pricing` namespace. Each stack has an alarm on it.
- The stack parameter `UnknownModelPolicy` chooses the rates: `default_family` (the default, Claude Sonnet),
  `zero_and_warn` ($0, so the usage never counts toward a dollar budget) or `max_family_and_warn` (the highest
  short-context rate per token type in the table, an over-estimate for a model priced below those rates).
- `gip deploy quota` and `gip deploy metering` do not pass this parameter, so each of them sets it back to
  `default_family`. Set it again after you run them.
- The Historical Usage Analytics views in Athena keep their own rates and still use Sonnet rates.
- An OpenAI model that is not in the rate table, a legacy model past its extended-access date and an
  application inference profile keep their earlier handling: the warning's metric and the alarms do not
  cover them, and they show in the function logs only.

The warning, the metric and the alarms are not live-tested. See
[Models without a known rate](QUOTA_MONITORING.md#models-without-a-known-rate).

## Identity providers that were live-tested

Only Amazon Cognito has been live-tested as the identity provider. The post names Okta as an example; Okta has
no entry in LIVE_VALIDATION.md. Before a pilot with a provider marked No, test sign-in yourself: the
[LV-10](LIVE_VALIDATION.md#lv-10-sessionnamebinding-live-sts-behavior-per-provider) and LV-11 procedures
([status table](LIVE_VALIDATION.md#status)) are written per provider.

| Provider | Live-tested | Record |
|---|---|---|
| Amazon Cognito user pool | Yes (2026-08-14) | Baseline run; LV-10 and LV-11 verified, LV-8 resolved negative, each "Cognito only" |
| Generic OIDC | Partial: the generic OIDC path, with a Cognito user pool as the provider | LV-18, 2026-10-02 and 2026-11-08 |
| Okta | No | [OPEN_ITEMS.md](OPEN_ITEMS.md) OI-2: skipped, no tenant was available |
| Microsoft Entra ID, Auth0, Google | No | No entry |
| IAM Identity Center | No | LV-18 lists it as not run |

## ChatGPT Work and Codex test scope

[LV-18](LIVE_VALIDATION.md#lv-18-chatgpt-work-and-codex-on-bedrock-runtime) records one tested
configuration: Codex CLI 0.160.0 (2026-10-02) and 0.167.0 (2026-11-08), source Region `eu-central-1`,
`global.openai.gpt-6-sol`, and generic OIDC with a Cognito user pool. It covered governed inference, the
denial of the `bedrock-mantle` endpoint, of other models and of other Regions, per-user metering and the
budget block. Not live-tested:

- **The US Geo profile.** For source Regions that start with `us-`, the generated configuration uses
  `us.openai.gpt-6-sol`. No run used it from an allowed US Region; the US Geo calls in LV-18 came from a
  Region outside the allowed list and were denied, as intended.
- **The ChatGPT desktop app and IDE extension**, and IAM Identity Center users.

Codex CLI sends no Claude Code telemetry, so only server-side metering in `max` mode counts its usage toward
a budget ([Shadow vs Max Mode](QUOTA_MONITORING.md#shadow-vs-max-mode)). Setup is in
[HARNESSES.md](HARNESSES.md#chatgpt-work-and-codex-desktop-app-cli-ide-extension).

## Claude apps gateway or credential-process

The post presents credential-process as the core path. The
[README](../../README.md#claude-apps-gateway-recommended-for-claude-apps) recommends Anthropic's Claude apps
gateway for Claude Code and Claude Desktop, and credential-process when you need IAM Identity Center or
clients other than Claude apps: internal AWS SDK applications, ChatGPT Work and Codex, OpenCode, Pi or Aider.
Both can run side by side in one account. The decision table, covering clients, when a spend block takes
effect, behavior when the spend store is down, cost attribution and identity providers, is in
[Gateway or credential-process](APPS_GATEWAY.md#gateway-or-credential-process).

## Other deployment paths

The post shows the interactive `gip init` wizard, which needs Python 3.10 to 3.13, Poetry, Git, Go 1.24 or
later and AWS CLI v2 on the administrator machine. Every path also needs an OIDC application in your identity
provider and Anthropic model access in Amazon Bedrock ([DEPLOYMENT_PATHS.md](DEPLOYMENT_PATHS.md)).

| Path | Start with | Prerequisites beyond those two |
|---|---|---|
| CloudFormation console, quick-create links | [LAUNCH_STACKS.md](LAUNCH_STACKS.md) | An S3 bucket you own for the templates, and AWS CLI on the machine that runs `scripts/publish-templates.sh`. Stacks deploy one at a time and you copy outputs between them. Client binaries still need Go 1.24 or later, or `gip package`. |
| GitOps answers file | `gip init --from-file answers.yaml` ([DEPLOYMENT_PATHS.md](DEPLOYMENT_PATHS.md)) | The wizard's tools, with no prompts. `gip init --export-answers answers.yaml` writes the file from an existing deployment. |
| Visual console | `poetry run gip console` ([CONSOLE.md](CONSOLE.md)) | The wizard's tools. A page served on 127.0.0.1 replaces the prompts and can export `answers.yaml`. |

## What else the repository contains

- Two-source usage measurement: server-side metering counts tokens from model invocation logs next to client
  telemetry, and alerts on drift between the two
  ([Drift Alerts](QUOTA_MONITORING.md#drift-alerts-reconciliation)).
- Prompt-cache savings in dollars ([MONITORING.md](MONITORING.md#measuring-prompt-cache-savings)).
- Model lifecycle alerts for models entering Legacy, extended access, premium pricing or end of life
  ([MODEL_LIFECYCLE.md](MODEL_LIFECYCLE.md)).
- Web search for Claude Desktop and memory for Claude Code and Claude Desktop, through Amazon Bedrock
  AgentCore ([WEB_SEARCH.md](WEB_SEARCH.md), [MEMORY.md](MEMORY.md)).
- A skills registry with publish, approve and distribute steps ([SKILLS_REGISTRY.md](SKILLS_REGISTRY.md)).
- Multi-account guidance and an SCP library ([MULTI_ACCOUNT.md](MULTI_ACCOUNT.md)).
- How each component behaves when it fails ([FAILURE_POSTURE.md](FAILURE_POSTURE.md)), and operational
  runbooks ([RUNBOOKS.md](RUNBOOKS.md)).
- The live-validation ledger: what was run against AWS, when, and with what result
  ([LIVE_VALIDATION.md](LIVE_VALIDATION.md)).

## Validate the controls step by step

These are the post's checks in the post's order. Each result below is what the sample is expected to print;
your account ID and values differ. The role name in the ARNs is the authentication stack's
`FederatedRoleName`: `BedrockCognitoFederatedRole` for a Cognito user pool, as in the post, and
`BedrockOktaFederatedRole`, `BedrockAzureFederatedRole`, `BedrockAuth0FederatedRole`,
`BedrockGoogleFederatedRole` or `BedrockOidcFederatedRole` for the other templates. Before a pilot, run
`poetry run gip test` on the administrator machine; it checks sign-in, role assumption and Amazon Bedrock
access, and every check is expected to pass. Run steps 1 to 4 and 6 on a macOS or Linux test machine (on
Windows, the binary in step 6 is `%USERPROFILE%\gip\credential-process.exe`).

1. Caller identity:

    ```bash
    aws sts get-caller-identity --profile <profile>
    ```

    Expected, with Direct STS federation (the wizard's default): an `Arn` of the form
    `arn:aws:sts::<account-id>:assumed-role/<role-name>/<email>`.

2. CloudTrail: send `claude -p "Reply with OK"`, then, with credentials that can read CloudTrail, look up the
    call in the Region of the Claude Code settings:

    ```bash
    aws cloudtrail lookup-events --region <region> \
      --lookup-attributes AttributeKey=EventName,AttributeValue=InvokeModelWithResponseStream \
      --max-items 50 \
      --query "Events[?Username=='<email>'].[EventTime,EventName,Username]" --output table
    ```

    Expected: at least one row with the session name from step 1. If there is none, repeat with
    `AttributeValue=InvokeModel`, or run it again later.

3. A model outside the allow list, such as an Amazon Nova model (the post uses `amazon.nova-pro-v1:0` in
    `us-east-1`):

    ```bash
    aws bedrock-runtime converse --profile <profile> --region <allowed-region> \
      --model-id <disallowed-model-id> \
      --messages '[{"role":"user","content":[{"text":"Hello"}]}]'
    ```

    Expected:

    ```text
    aws: [ERROR]: An error occurred (AccessDeniedException) when calling the Converse operation: User:
    arn:aws:sts::<account-id>:assumed-role/<role-name>/<email> is not authorized to perform:
    bedrock:InvokeModel on resource: arn:aws:bedrock:<allowed-region>::foundation-model/<disallowed-model-id>
    because no identity-based policy allows the bedrock:InvokeModel action
    ```

4. A Region outside the allowed list, with a Claude inference profile ID that Region supports:

    ```bash
    aws bedrock-runtime converse --profile <profile> --region <disallowed-region> \
      --model-id <claude-inference-profile-id> \
      --messages '[{"role":"user","content":[{"text":"Hello"}]}]'
    ```

    Expected: the same `AccessDeniedException`, on the resource
    `arn:aws:bedrock:<disallowed-region>:<account-id>:inference-profile/<claude-inference-profile-id>`.

5. Optional, on the administrator machine: set `enable_finegrained_quotas` to `true` in
    `~/.gip/profiles/<profile>.json`, run `poetry run gip deploy quota`, then set a low limit (or use the dollar
    version in [Budgets in dollars or tokens](#budgets-in-dollars-or-tokens)):

    ```bash
    poetry run gip quota set-user <email> --monthly-limit 1K --enforcement block
    ```

    Expected: `Created user quota policy for <email>` (or `Updated existing user quota policy for <email>`
    when the user already has one), then `Monthly limit: 1.0K` and `Enforcement: block (monthly), alert (daily)`.
    A new policy also prints a note between those two lines: token limits include cache reads.

6. Optional: run prompts in Claude Code until `poetry run gip quota usage <email>` shows usage above the limit.
    Client usage totals update every 15 minutes. Then clear the cached credentials and request new ones:

    ```bash
    ~/gip/credential-process --profile <profile> --clear-cache
    ~/gip/credential-process --profile <profile>
    ```

    Expected: the first command prints `Cleared cached credentials for profile '<profile>'`. The second asks
    you to sign in again, returns no credentials and prints:

    ```text
    ============================================================
    ACCESS BLOCKED - QUOTA EXCEEDED
    ============================================================

    Monthly quota exceeded: <used> / 1,000 tokens (<percent>%). Contact your administrator for assistance.

    Current Usage:
      Monthly: <used> / 1,000 tokens (<percent>%)

    Policy: user:<email>

    To request an unblock, contact your administrator.
    ============================================================
    ```

    With a dollar limit, the message line under the banner is
    `Monthly spend limit exceeded: $<spent> / $1.00 (<percent>%). Contact your administrator.` The
    [2026-10-28 replay](LIVE_VALIDATION.md#2026-10-27-sidecar-validation) recorded a quota block
    (`ACCESS BLOCKED - QUOTA EXCEEDED`, no credentials) and the new sign-in after `--clear-cache`; it does not
    say whether the limit was in dollars or tokens.

7. Remove the test limit with `poetry run gip quota delete user <email>` on the administrator machine (confirm
    when asked, or add `--force`).
