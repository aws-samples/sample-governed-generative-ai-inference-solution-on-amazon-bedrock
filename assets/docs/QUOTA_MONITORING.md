# Claude Code Quota Monitoring

Quota monitoring tracks user token consumption and sends automated alerts when usage thresholds are exceeded, helping administrators manage costs and prevent unexpected overages.

## Overview

The quota monitoring system is an optional CloudFormation stack that integrates with the dashboard stack to track monthly token consumption per user and send SNS alerts at configurable thresholds.

### Key Features

- **Per-user token tracking**: Monthly and daily consumption monitoring for each authenticated user
- **Fine-grained quota policies**: Set limits at user, group, or default levels with precedence rules
- **Multiple limit types**: Monthly tokens and daily tokens
- **Configurable thresholds**: Alerts at 80%, 90%, and 100% of limits
- **JWT group integration**: Automatically extract group membership from identity provider claims
- **Alert deduplication**: One alert per threshold per limit type per user per period
- **DynamoDB storage**: Efficient tracking with automatic TTL cleanup

### Architecture Components

- **UserQuotaMetrics Table**: DynamoDB table storing monthly/daily usage totals with token type breakdown
- **QuotaPolicies Table**: DynamoDB table storing fine-grained quota policies (user/group/default)
- **Quota Monitor Lambda**: Scheduled function checking thresholds every 15 minutes
- **SNS Topic**: Alert delivery to administrators (`gip-quota-alerts`, encrypted at rest with a stack-owned KMS key)
- **EventBridge Rule**: Lambda scheduling
- **Metrics Aggregator Integration**: Updates quota table during metric processing

### Usage reconciliation and credential decision flow

```mermaid
flowchart TB
    CentralOTEL["Central verified ingress<br/>ALB-validated OIDC identity"]
    SidecarOTEL["Sidecar OTEL token counts<br/>local/client-asserted identity"]
    AggregateOTEL["Shared-token or unverified OTEL<br/>AGGREGATE ONLY"]
    PromQL["CloudWatch PromQL"]
    Schedule["EventBridge<br/>every 15 minutes"]
    Monitor["gip-quota-monitor"]

    Runtime["Bedrock Runtime invocation"]
    LoggingConfig{"Invocation logging config"}
    Managed["Stack-created<br/>body delivery flags OFF"]
    Adopted["Adopted only after<br/>metadata-only validation"]
    InvocationLogs["Bedrock model invocation logs<br/>service-generated records"]
    Processor["gip-metering-processor<br/>requestId deduplication"]
    Binding{"SessionNameBinding"}
    Skipped["Malformed, missing-ID, or zero/invalid-token record<br/>rejected before dedup<br/>InvalidRecords metric + alarm"]

    Usage["UserQuotaMetrics<br/>client totals and server_* totals"]
    UsageCmd["gip quota usage<br/>client totals only"]
    Policies["QuotaPolicies<br/>user, group, default"]
    Drift["MeteringDrift metric<br/>and SNS alert above threshold"]

    Credential["credential-process<br/>issuance or periodic re-check"]
    Auth["QuotaCheckApi<br/>JWT authorizer or AWS_IAM"]
    Check["gip-quota-check"]
    Mode{"Metering mode"}
    Limit{"Effective policy<br/>limit exceeded?"}
    Allow["Allow credential issuance"]
    Deny["Deny credential issuance"]

    CentralOTEL --> PromQL
    SidecarOTEL --> PromQL
    AggregateOTEL -.->|excluded from per-user quota| PromQL
    Schedule --> Monitor
    PromQL --> Monitor -->|client totals| Usage
    LoggingConfig -->|created by stack| Managed --> InvocationLogs
    LoggingConfig -->|AdoptExistingConfig=true| Adopted --> InvocationLogs
    Runtime -->|service emits| InvocationLogs
    InvocationLogs --> Processor -->|tamper-resistant counts| Binding
    Binding -->|email or sub: STS-enforced| Usage
    Binding -.->|none: per-user label is client-asserted| Usage
    Processor -.-> Skipped
    Monitor -->|compare client vs server| Drift
    Usage -->|client totals| UsageCmd

    Credential --> Auth --> Check
    Usage --> Check
    Policies --> Check
    Check --> Mode
    Mode -->|shadow: client totals| Limit
    Mode -->|max: max of client and server| Limit
    Limit -->|no, alert-only, no policy, or active unblock| Allow
    Limit -->|yes and block mode| Deny
    Check -.->|identity missing or internal error; default| Deny
```

The two usage records are deliberately independent: client telemetry comes through the OTEL path, while server totals come from Bedrock Runtime invocation logs. Service-generated token counts are tamper-resistant, but their **Direct STS per-user attribution is trustworthy only with `SessionNameBinding=email`**. With `SessionNameBinding=none`, the session name and resulting per-user server bucket remain client-asserted. With `SessionNameBinding=sub`, the session name is IdP-bound but is the token's subject, which the processor cannot map to a user, so server figures land under `UNATTRIBUTED#<role>`. `gip deploy` refuses `metering_mode: max` for a Direct STS profile without `email` binding, and, when a run deploys the quota or metering stack without the auth stack, for a deployed auth stack whose `SessionNameBinding` is not `email` (or that it can't read, or whose status doesn't end in `_COMPLETE`).

`shadow` observes drift without changing enforcement; `max` evaluates the higher client or server figure. Neither mode repairs untrusted identity labels or processor records that fail to accrue. There is no `strict` mode. `bedrock-mantle` is denied to governed credentials (for IAM Identity Center, when the permission set carries the deny) because it does not produce the invocation logs required by this flow.

This decision applies to the **credential-process/direct IAM path** at credential issuance and periodic re-check, not inline to every Bedrock request. Claude Apps Gateway applies its own inline spend controls from its own PostgreSQL store, not from this sample's quota tables, so the two are not a unified hard cap. Server-side metering can still add gateway traffic to a user's quota row: see [Traffic through Claude Apps Gateway](#traffic-through-claude-apps-gateway).

## Configuration

> **Prerequisites**: Monitoring must be enabled and the dashboard stack deployed. See the [CLI Reference](CLI_REFERENCE.md#deploy-deploy-infrastructure) for deployment details.

During `gip init` with OIDC sign-in, quota monitoring is **enabled by default** when monitoring is enabled. After **Yes** to `Enable quota monitoring?`, you'll be prompted to configure:
- How to limit usage: a budget in US dollars per user (the default: $50 a month, with an optional daily budget) or a token count
- With a token count: the monthly token limit per user (default: 225 million tokens), with automatic threshold calculation (80% warning at 180M, 90% critical at 202.5M) and a daily token limit with burst buffer (auto-calculated from monthly)
- Enforcement modes for daily and monthly limits

With IAM Identity Center sign-in, the question is `Enable quota enforcement?`, off by default, and after **Yes** the wizard asks the same questions. After **No** on either path, it asks none of them.

Deploy using `poetry run gip deploy` (deploys all enabled stacks) or `poetry run gip deploy quota` for just the quota stack. The OIDC configuration is automatically passed from your profile settings. For complete deployment instructions, see the [CLI Reference](CLI_REFERENCE.md#deploy-deploy-infrastructure).

## Cost-Based Enforcement (Recommended)

Set dollar limits instead of (or alongside) token limits. Cost is calculated server-side using per-model Bedrock pricing rates.

### How it works

1. `quota_monitor` queries PromQL by `(user.email, type, model)` every 15 minutes
2. Each token batch is priced using the actual model: Opus tokens × Opus rate, Sonnet tokens × Sonnet rate
3. `cost_usd` and `daily_cost_usd` are accumulated in DynamoDB alongside raw token counts
4. `quota_check` compares against `monthly_cost_limit` / `daily_cost_limit` from the policy

### Setting cost limits

```bash
# Set a $50/month budget for a user (--monthly-usd, --budget and --monthly-cost-limit set the same limit)
gip quota set-user user@company.com --monthly-usd 50

# Set a $10/day budget for a team (--daily-usd, --daily-budget and --daily-cost-limit set the same limit)
gip quota set-group engineering --daily-usd 10

# Interactive mode (asks for a budget when no limit flag is given; needs a terminal)
gip quota set-user user@company.com
```

`gip quota` prints a dollar limit with its unit and marks it as an estimate, because it is compared with the
estimated cost of the tokens used, not with your bill:

```text
Created user quota policy for user@company.com
  Monthly budget: $50.00 (estimate)
  Enforcement: alert (monthly), alert (daily)
```

### Pricing rates ($/MTok)

| Model | Input | Output | Cache Read | Cache Write |
|-------|-------|--------|------------|-------------|
| Fable | $10.00 | $50.00 | $1.00 | $12.50 |
| Opus | $5.00 | $25.00 | $0.50 | $6.25 |
| Sonnet | $3.00 | $15.00 | $0.30 | $3.75 |
| Haiku | $1.00 | $5.00 | $0.10 | $1.25 |
| GPT-6 Sol (Global / US Geo) | $2.00 / $2.20 | $10.00 / $11.00 | $0.20 / $0.22 | $2.50 / $2.75 |
| GPT-6.1 Sol (Global / US Geo) | $2.00 / $2.20 | $10.00 / $11.00 | $0.10 / $0.11 | $2.50 / $2.75 |
| GPT-6 Luna (Global / US Geo) | $0.10 / $0.11 | $0.50 / $0.55 | $0.01 / $0.011 | $0.125 / $0.1375 |
| GPT-6 Astra (Global / US Geo) | $10.00 / $11.00 | $50.00 / $55.00 | $1.00 / $1.10 | $12.50 / $13.75 |

OpenAI rows are the short-context (272K input tokens or fewer) Standard-tier
rates from the Amazon Bedrock model cards, retrieved 2026-10-02; GPT-5.6
Sol/Terra/Luna and the long-context rates are in `shared/pricing.py` with their
source URLs.

Rates are overridable via `BEDROCK_PRICING_RATES_JSON` Lambda env var.

### Legacy / extended-access pricing

Bedrock legacy models can carry a provider-set price uplift during the *public
extended access* phase ([model lifecycle](https://docs.aws.amazon.com/bedrock/latest/userguide/model-lifecycle.html)).
`shared/pricing.py` handles this per model, date-aware:

| Model | Behavior |
|-------|----------|
| Claude Opus 4 / 4.1 | Metered at their own `opus-legacy` rates ($15/$75/MTok) — the generic Opus family ($5/$25) under-meters this generation 3x |
| Claude 3.5 Sonnet v1/v2 | Metered at the published extended-access rate ($6/$30, 2x standard) since 2025-12-01 |
| Claude Sonnet 4, Claude 3.7 Sonnet, Claude 3 Haiku, Claude 3 Sonnet | Extended access active, but the provider premium is **not published** — metered at standard family rates with a structured `WARNING` log (`event: unpriced_extended_access`), never a silently invented number |

When AWS Health announces the premium for an unpriced model, supply it via
`BEDROCK_PRICING_RATES_JSON` under the `override_rate_key` named in the warning
(e.g. `{"sonnet-4-extended": {"input": ..., "output": ...}}`) — the rate then
applies automatically and the warning stops. Until then, cost estimates for
those models **understate** actual spend during extended access.

### Models without a known rate

In the quota monitor and the metering processor, a model ID gets its rate from
the family name inside it: an ID that contains
`fable`, `opus`, `sonnet` or `haiku` is priced at that family's rate in the
table above, an OpenAI ID that is in the table uses its OpenAI row, and an
application inference profile ARN is priced at 0 (it does not name its model). Any other ID has no
rate in `shared/pricing.py`: for example an Amazon Nova, Meta Llama, Mistral,
DeepSeek or Qwen ID, or an invocation log record without a model ID. The quota
monitor (client telemetry) and the server-side metering processor price those
IDs with the `UnknownModelPolicy` stack parameter:

| `UnknownModelPolicy` | Rate used | Effect on cost figures and USD budgets |
|---|---|---|
| `default_family` (default) | Claude Sonnet: $3.00 input, $15.00 output, $0.30 cache read, $3.75 cache write per 1M tokens | The same numbers as before this setting existed. Wrong by the difference between the model's real price and Sonnet's, in either direction. |
| `zero_and_warn` | $0 on every token type | The model's usage never uses up a USD budget, so a user is never blocked or alerted for it. Token limits still count its tokens. |
| `max_family_and_warn` | For each token type, the highest rate of any family in the table, short-context rates only. Today that is the Claude Opus 4 / 4.1 rate on all four: $15.00, $75.00, $1.50 and $18.75 per 1M tokens | At or above the real cost of any model priced at or below those rates, so a budget blocks early rather than late. Rate overrides in `BEDROCK_PRICING_RATES_JSON` are included. |

The policy changes nothing for an ID that has a rate, and it does not change
token counts, so token-based limits behave the same under every policy.

Three other cases are priced without the model's own rate and are outside this
setting. They keep their earlier handling, and `UnknownModelPolicy`, the
`UnknownModelPriced` metric and the two alarms do not cover them: they show in
the function logs only.

- An OpenAI ID that is not in the table is priced at the GPT-6 Astra US Geo
  rate ($11.00 input and $55.00 output per 1M tokens) and logs one
  `unpriced_openai_model` warning per ID per function instance.
- A legacy model past its extended-access date, with no premium configured, is
  priced at its standard rate and logs `unpriced_extended_access` (see
  the section above).
- An application inference profile ARN is priced at 0. The metering processor
  logs a warning line for it; the quota monitor logs nothing.

Under every policy, the first time a function instance prices such a model ID
it logs one structured warning line, `"event": "unknown_model_default_family"`,
with the model ID (cut to 256 characters), the policy and the rate family used.
A later call with the same ID in the same instance logs nothing, and a new
instance (after a cold start) logs it again. After 1,000 distinct such IDs in
one instance, it logs one `unknown_model_warning_limit_reached` line, which
carries the same metric, and prices later new IDs by the policy without a line. The warning line is also a CloudWatch
embedded metric, `UnknownModelPriced` in the `GIP/Pricing` namespace with a
`FunctionName` dimension, and each stack alarms on it for its own function:

- quota-monitoring stack: `QuotaMonitorUnknownModelAlarm`, on
  `gip-quota-monitor`, notifying the quota alert topic. It has no fixed alarm
  name; find it by that logical ID in the stack's resources.
- quota-metering stack: `MeteringUnknownModelAlarm`, named
  `<stack name>-unknown-model-priced`, on `gip-metering-processor` in each
  region, notifying `AlarmTopicArn` when you set one.

The metric counts first sightings per instance, not tokens or requests: the
alarm returns to OK after a quiet period while the model is still being
priced, so treat one alarm as "a model without a rate is in use" and find the
model ID in the function's log group:

```text
fields @timestamp, model_id, policy, metered_family
| filter event = "unknown_model_default_family"
| sort @timestamp desc
```

To choose a policy, update the stack with the `UnknownModelPolicy` parameter,
for example in the CloudFormation console (Update stack, use the current
template, change only this parameter). With `aws cloudformation update-stack`,
pass `UsePreviousValue=true` for every other parameter, because CloudFormation
gives a parameter you leave out its template default. Set the same value on
the quota-monitoring stack and on every quota-metering stack: in `max` metering
mode the quota check enforces on the higher of the client and server figures,
so a zero on one side does not lower the other. `gip deploy quota` and
`gip deploy metering` do not pass this parameter, so each of them sets it back
to `default_family`: set it again after you run them.

To price a model at its own rate, add a family with its published rates and
source to `DEFAULT_RATES` in `shared/pricing.py`, add its match to
`resolve_model_family()` ahead of the last step, and redeploy both stacks.
`BEDROCK_PRICING_RATES_JSON` cannot do this: it changes the rates of existing
families, so overriding `sonnet` would also change every Sonnet model.

Two limits. A newer Claude model whose ID names a family is priced at that
family's rate, with no warning, even if its own price differs. And the
Historical Usage Analytics views in Athena price with their own copy of the
rates in `analytics-pipeline.yaml`: they still use Sonnet rates for these
models, with no warning, and `UnknownModelPolicy` does not apply to them.

The warning, the metric and the alarms are covered by unit and template tests
only; the query and the parameter update above have no test. None of this has
been run against a live deployment (not live-tested).

### Handles opusplan correctly

When using `opusplan` (Opus planning + Sonnet execution), each token batch includes the model dimension from OTEL. Opus tokens are priced at Opus rates, Sonnet tokens at Sonnet rates — no blending assumptions.

### Backward compatible

- Cost limits default to 0 (disabled) — existing token-only deployments unaffected
- Token limits still work independently — both can coexist
- `cost_usd` field appears in DynamoDB on next `quota_monitor` run (ADD operation, non-breaking)

> ⚠️ Cost estimates use published on-demand Bedrock rates. Actual billing may differ with committed throughput or custom agreements. Use AWS Cost Explorer for billing truth.

> **Why not use the client-side `claude_code.cost.usage` metric?** Claude Code emits a cost estimate natively, but it uses generic Anthropic rates (not Bedrock-specific), resets per session (not accumulated monthly), and cannot be trusted for enforcement (client-controlled). Server-side calculation from service-generated token counts is tamper-resistant, uses admin-configurable Bedrock rates, and aggregates across all sessions. Trusted Direct STS per-user attribution still requires `SessionNameBinding`.

> **CoWork support:** credential-process checks quota when it refreshes Claude Desktop's credentials, but Desktop telemetry is aggregate-only, so Desktop usage isn't counted toward individual quota records. See [CoWork 3P Usage Counting](#cowork-3p-usage-counting).


## Token-Based Limits (Legacy)

| Parameter               | Default     | Description                                    |
| ----------------------- | ----------- | ---------------------------------------------- |
| MonthlyTokenLimit       | 225M tokens | Default maximum per user per month             |
| DailyTokenLimit         | ~8.25M tokens| Daily limit (auto-calculated with burst buffer)|
| BurstBufferPercent      | 10%         | Daily buffer for usage variation (5-25%)       |
| MonthlyEnforcementMode  | block       | Block access when monthly limit exceeded       |
| DailyEnforcementMode    | alert       | Alert only when daily limit exceeded           |
| Warning Threshold       | 80% (180M)  | First alert level                              |
| Critical Threshold      | 90% (202.5M)| Second alert level                             |
| Check Frequency         | 15 minutes  | Lambda execution interval                      |
| Alert Retention         | 60 days     | DynamoDB TTL for deduplication                 |
| EnableFinegrainedQuotas | false       | Enable fine-grained policy support             |

To update limits: Re-run `gip init` and redeploy with `gip deploy quota`.

## Daily Limits and Bill Shock Protection

To prevent unexpected costs from runaway usage, the system auto-calculates a daily limit from your monthly quota with a configurable burst buffer.

### Why Daily Limits?

Without daily limits, a user could consume their entire monthly quota in just 2-3 days of heavy usage, leading to unexpected costs or blocked access mid-month. Daily limits catch runaway usage within 24 hours while still allowing legitimate work patterns.

### Calculation

```
daily_limit = monthly_limit ÷ 30 × (1 + burst_buffer%)
```

Example with 225M monthly limit and 10% burst:
- Base daily: 225,000,000 ÷ 30 = 7,500,000 tokens/day
- With 10% burst: 7,500,000 × 1.10 = **8,250,000 tokens/day**

### Burst Buffer Guidance

The burst buffer allows for legitimate daily variation above the average:

| Buffer | Daily (225M/month) | Use Case |
|--------|-------------------|----------|
| 5% (strict)  | 7,875,000 tokens | Tight cost control, heavy days blocked quickly |
| 10% (default)| 8,250,000 tokens | Balanced protection for typical usage |
| 25% (flexible)| 9,375,000 tokens | Allows 1.25x average days, catches only extreme spikes |

### Enforcement Modes

Each limit type can be configured with different enforcement:

| Mode | Behavior | Use Case |
|------|----------|----------|
| **alert** | Send notifications, allow continued use | Monitoring, soft limits |
| **block** | Deny credential issuance when exceeded | Hard cost control |

**Recommended defaults:**
- **Daily**: `alert` - Warn about unusual patterns, don't interrupt work
- **Monthly**: `block` - Hard stop at budget limit

### Example Configuration

```
Monthly Limit: 225,000,000 tokens (block)
Daily Limit:   8,250,000 tokens (alert)
Burst Buffer:  10%

Behavior:
- Day 1: User consumes 9M tokens → Daily alert sent
- Day 2: User consumes 8.5M tokens → Daily alert sent
- Day 3-5: Normal usage (~7M/day) → No alerts
- Day 15: Monthly usage reaches 180M → 80% warning alert
- Day 20: Monthly usage reaches 225M → Access blocked
```

## Fine-Grained Quota Policies

Fine-grained quotas allow administrators to set different limits for different users and groups, with a clear precedence hierarchy.

To turn them on, set the profile field `enable_finegrained_quotas` to `true`, or set `quota.enable_finegrained_quotas: true` in the answers file of `gip init --from-file` (which also needs `quota.enabled: true`), then redeploy the quota stack with `gip deploy quota`. An answers file that leaves the key out keeps the value the profile already has, and `false` turns the policies off again. The answers-file key is unit-tested; not live-tested.

### Policy Types

1. **User Policies**: Apply to a specific user by email address
2. **Group Policies**: Apply to all users in a group (from JWT claims)
3. **Default Policy**: Applies to all users without a more specific policy

### Policy Precedence

When determining the effective quota for a user:

1. **User-specific policy** (highest priority): If a policy exists for the user's email, use it
2. **Group policy**: If the user belongs to multiple groups with policies, the quota check evaluates **each** enabled group policy on its own and denies when any one of them would deny. Adding a group can therefore never lift a limit another group blocks on: a `block` group still blocks at its limit when the user is also in an alert-only group with a lower limit. When none of them denies, the response and `gip quota show` name the group policy with the **lowest limit**; `gip quota show` also lists every group policy it checks
3. **Default policy**: If no user or group policy applies, use the default. It applies only to users with no user or group policy, so a user in any group that has a policy is governed by the group policies even when the default is stricter, which makes group membership an administrator's decision
4. **No policy**: If no policies are defined, usage is **unlimited** (quota monitoring disabled for that user)

Threshold alerts (the 80%, 90% and 100% emails from the quota monitor) never follow group policies, because usage records carry no groups. With fine-grained quotas, the quota monitor uses the user policy, else the default policy, so a user whose only policies are group policies gets no threshold alert, although those policies can block them. Without fine-grained quotas, it uses the deployment's limits.

### Limit Types

Each policy can configure two types of limits:

| Limit Type           | Description                                                | Reset Period      |
| -------------------- | ---------------------------------------------------------- | ----------------- |
| Monthly budget       | Maximum estimated cost in US dollars per calendar month    | 1st of each month |
| Daily budget         | Maximum estimated cost in US dollars per day               | UTC midnight      |
| Monthly token limit  | Maximum tokens per calendar month                          | 1st of each month |
| Daily token limit    | Maximum tokens per day                                     | UTC midnight      |

### Managing Policies with CLI

Use the `gip quota` commands to manage policies:

```bash
# Set a user-specific policy: a dollar budget (recommended)
gip quota set-user john.doe@company.com --monthly-usd 100 --daily-usd 10

# Or a token limit
gip quota set-user john.doe@company.com --monthly-tokens 500M --daily-tokens 20M

# Set a group policy
gip quota set-group engineering --monthly-usd 400

# Set the default policy for all users
gip quota set-default --monthly-usd 50

# List all policies
gip quota list
gip quota list --type group

# Show effective policy for a user
gip quota show john.doe@company.com --groups "engineering,ml-team"

# View current usage against limits
gip quota usage john.doe@company.com

# Delete a policy
gip quota delete group engineering

# Temporarily unblock a user who exceeded quota
gip quota unblock john.doe@company.com --duration 24h
```

The flags `--monthly-usd`, `--daily-usd`, `--monthly-tokens` and `--daily-tokens` name their unit. They set the
same limits as `--budget` (or `--monthly-cost-limit`), `--daily-budget` (or `--daily-cost-limit`),
`--monthly-limit` and `--daily-limit`, which keep working; give one flag per limit. A daily token limit given
without a monthly token limit and without a dollar flag is refused.

Every limit that `gip quota` prints carries its unit: `Monthly limit: 1,000 tokens` for a token limit and
`Monthly budget: $50.00 (estimate)` for a dollar one, in `set-user`, `set-group`, `set-default`, `show`,
`list` and `usage`. A policy with no monthly limit of either kind shows `Monthly limit: none`.

`gip quota usage` shows the usage that client telemetry reports: the `total_tokens`, `daily_tokens`,
`estimated_cost` and `daily_cost_usd` fields of the user's month row, not its `server_*` fields. With
[server-side metering](#server-side-metering-tamper-resistant-counts) in `max` mode, the quota check decides on
the higher of the two, so the command shows less than the figure a block is decided on whenever client telemetry
missed usage that the server counted: while the user's sidecar is stopped, for example, or for ChatGPT Work and
Codex users, who send no Claude Code telemetry. In the run recorded as [LV-20](LIVE_VALIDATION.md#lv-20-the-2026-12-release-as-an-upgrade-validate-quota-units-guardrail-scope), it showed 2,937%
for a user blocked at 11,077%, and $0.00 for a user blocked at 221% who had no client telemetry. The figure the
check enforces is in the block message: credential-process prints it, and `gip validate --quota` repeats it on its
Quota block line. Both print it for a user over a blocking limit; for a user within quota, the quota API's
message carries no figure.

When you set a token limit for a user or a group while the default policy is a dollar budget, the command
says that the token limit replaces that budget for that user, or for that group's members, only, and prints the
command that reverts it: `gip quota delete user <email>` or `gip quota delete group <name>`, followed by
`--profile <name>` when you gave one. See [Policy Precedence](#policy-precedence).

### Token Value Shortcuts

The CLI supports human-readable token values:

- `225M` = 225,000,000 (225 million) - default limit
- `500K` = 500,000 (500 thousand)
- `1B` = 1,000,000,000 (1 billion)

### Group Membership from JWT Claims

The system automatically extracts group membership from JWT token claims:

- `groups`: Standard groups claim
- `cognito:groups`: Amazon Cognito groups
- `custom:department`: Custom department claim (treated as a group)

Configure your identity provider to include group claims in the JWT tokens issued to users.

## Alert Management

After deployment, subscribe to the SNS topic for notifications:

```bash
# Get topic ARN from stack outputs
aws cloudformation describe-stacks --stack-name <quota-stack-name> \
  --query 'Stacks[0].Outputs[?OutputKey==`QuotaAlertTopicArn`].OutputValue' \
  --output text

# Subscribe (email, SMS, HTTPS webhook, etc.)
aws sns subscribe --topic-arn <arn> --protocol email --notification-endpoint admin@company.com
```

The topic the stack creates is encrypted at rest with a stack-owned KMS key
(`alias/<quota-stack-name>-quota-alerts`). Its key policy authorizes SNS,
CloudWatch alarms, and EventBridge, while conditional IAM managed policies
grant the two monitor Lambda roles the `kms:GenerateDataKey`/`kms:Decrypt`
access that publishing requires; subscribers need nothing extra. The key ARN
is exported as `QuotaAlertTopicKmsKeyArn` for stacks that reuse the topic (the
model lifecycle template accepts it as `AlertTopicKmsKeyArn`). If you bring
your own encrypted topic, pass both `AlertTopicArn` and
`AlertTopicKmsKeyArn`. The stack then adds exact KMS identity grants to
`QuotaMonitorRole` and, when bypass detection is enabled,
`SidecarMonitorRole`; no post-deploy IAM patch is required.

The stack does not modify customer-owned SNS topic or KMS key resource policies.
Those policies must permit the publishers: CloudWatch alarms and the Lambda
roles as applicable. For a cross-account topic or key, both resource policies
remain your responsibility in the resource-owning account.

### Alert Types

The system sends alerts for two limit types, each with three threshold levels:

#### Monthly Token Alert

Sent when monthly token usage exceeds 80%, 90%, or 100% of the monthly limit.

#### Daily Token Alert

Sent when daily token usage exceeds 80%, 90%, or 100% of the daily limit. Daily alerts can be sent each day (they include the date in the deduplication key).

### Sample Alert Content

```
Subject: Claude Code CRITICAL - Monthly Token Quota - 92%

Claude Code Usage Alert - Monthly Token Quota

User: john.doe@company.com
Alert Level: CRITICAL
Month: November 2025
Policy: group:engineering

Current Usage: 207,000,000 tokens
Monthly Limit: 225,000,000 tokens
Percentage Used: 92.0%

Days Remaining in Month: 8
Daily Average: 9,409,091 tokens
Projected Monthly Total: 282,272,727 tokens

---
This alert is sent once per threshold level per month.
```

Alerts are deduplicated - each threshold triggers only once per user per period, with history stored in DynamoDB (60-day TTL).

## User Notifications

When users approach or exceed their quota limits, they receive visual notifications in both the terminal and browser.

### Browser Notification

The credential provider opens a browser page showing quota status when:

| Condition | Browser Opens? | Access Granted? |
|-----------|----------------|-----------------|
| Within quota (<80%) | No | Yes |
| Warning (80-99%) | Yes (yellow) | Yes |
| Blocked (100%+) | Yes (red) | No |

The browser page displays:
- **Status header**: Warning (⚠️) or Blocked (🚫)
- **Monthly usage**: Progress bar with percentage (if a monthly token limit is set)
- **Daily usage**: Progress bar with percentage (if daily limits configured)
- **Message**: Explanation and guidance

### Terminal Output

In addition to browser notifications, the terminal shows:

**Warning (80%+ usage):**
```text
============================================================
QUOTA WARNING
============================================================
  Monthly: 180,000,000 / 225,000,000 tokens (80.0%)
  Daily: 6,600,000 / 8,250,000 tokens (80.0%)
============================================================
```

**Blocked (100%+ usage):**
```text
============================================================
ACCESS BLOCKED - QUOTA EXCEEDED
============================================================

Monthly quota exceeded: 225,000,000 / 225,000,000 tokens (100.0%).
Contact your administrator for assistance.

Current Usage:
  Monthly: 225,000,000 / 225,000,000 tokens (100.0%)

Policy: user:john.doe@company.com

To request an unblock, contact your administrator.
============================================================
```

**Blocked by a dollar budget:** the message gives the dollar figures. The `Current Usage` lines show only token
limits that are set, so a policy with a dollar budget and no token limit has none (the browser page likewise
has no monthly token bar):
```text
============================================================
ACCESS BLOCKED - QUOTA EXCEEDED
============================================================

Monthly spend limit exceeded: $50.12 / $50.00 (100.2%). Contact your administrator.

Policy: user:john.doe@company.com

To request an unblock, contact your administrator.
============================================================
```

### Periodic Quota Re-Check

By default, quota is re-checked every 30 minutes even when credentials are cached. The re-check runs only when credential-process runs for the profile's credentials, and for an OIDC sign-in profile when that happens depends on `credential_storage`. (On an IAM Identity Center profile, credential-process keeps no credential cache and checks the quota each time it runs, `source/go/cmd/credential-process/idc.go`, so the interval does not apply.)

- **`keyring`:** credential-process keeps the credentials in the OS keyring and writes nothing to `~/.aws/credentials`, so a client runs it when it needs credentials and holds none, as when a new Claude Code session starts ([process credential provider](https://docs.aws.amazon.com/sdkref/latest/guide/feature-process-credentials.html)). This follows from the code; it is not live-tested.
- **`session` (the default):** credential-process writes the credentials to the profile's section of `~/.aws/credentials`, and an AWS SDK takes them from that file before it considers `credential_process` (as `RemoveFromCredentialsFile` in `source/go/internal/storage/session.go` notes). So a new session uses the keys in the file without running credential-process, and the quota is not re-checked then. credential-process runs again when something else asks it for the profile's credentials: with sidecar monitoring, the local collector, which uses its own `<profile>-collector` AWS profile, whenever its AWS SDK asks for credentials, for example when the collector starts; the `awsAuthRefresh` command that `gip package` sets in Claude Code's settings, which Claude Code runs after a credential failure, so not while the keys in the file are valid; or any client once the profile's section is gone from the file (`credential-process --clear-cache` removes it). In the run recorded as [LV-20](LIVE_VALIDATION.md#lv-20-the-2026-12-release-as-an-upgrade-validate-quota-units-guardrail-scope) (sidecar monitoring, Direct STS), the first Claude Code prompt after a block was answered, and the block took effect when the collector ran credential-process. Without a sidecar, the block can take effect only when the credentials in the file expire (`max_session_duration`, which `gip init` proposes as 12 hours for Direct STS); that follows from the code and was not run.

A client that already holds credentials keeps using them until they near expiry, so a block doesn't end a running session. The interval bounds how long credential-process keeps returning cached credentials after a block, each time it runs; it is not the delay before a block takes effect. To shorten that delay, lower `max_session_duration` ([Recommendation for Tight Enforcement](#recommendation-for-tight-enforcement)); with `credential_storage: keyring`, a new session also runs credential-process (by the code; not live-tested).

Configure during `gip init`:

| Interval | When credential-process re-checks before returning cached credentials | UX Impact |
|----------|----------------------------------------------------------------------|-----------|
| 0 | Each time it runs | ~200ms each time it runs |
| 15 | When 15 minutes have passed since the last check | Minimal |
| 30 (default) | When 30 minutes have passed since the last check | Imperceptible |
| 60 | When an hour has passed since the last check | None |

**How it works:**

1. User requests credentials (cached or fresh)
2. If last quota check was more than `interval` minutes ago:
   - Call quota API (~200ms)
   - Update timestamp
3. If blocked: Show browser notification, deny credentials
4. If warning (80%+): Show browser notification, issue credentials
5. If OK: Issue credentials silently

**Trade-offs:**

- **Interval = 0** (strictest): Every credential-process run checks quota. Adds ~200ms latency to each credential request. Use for strict cost control; a block still takes effect only when credential-process runs (see above).
- **Interval = 30** (recommended): Balance between enforcement tightness and user experience. New credential requests are blocked within 30 minutes of exceeding quota; a running session keeps its credentials until they expire.
- **Interval = 60+** (relaxed): Minimal impact, but credential-process may keep returning cached credentials for up to an hour after a block.

The check happens in the background when returning cached credentials - users only see a browser notification if their quota status changes.

## Bulk Policy Management

For organizations with many users, the CLI provides import/export commands to manage policies in bulk.

### Export Policies

Export existing policies to JSON or CSV for backup, audit, or migration:

```bash
# Export all policies to JSON
gip quota export policies.json

# Export to CSV for spreadsheet editing
gip quota export policies.csv

# Export only user policies
gip quota export users.json --type user
```

### Import Policies

Import policies from a file:

```bash
# Import from CSV, creating new and updating existing
gip quota import users.csv --update

# Preview changes without applying
gip quota import users.csv --dry-run

# Auto-calculate daily limits (monthly / 30 + burst buffer)
gip quota import users.csv --auto-daily --burst 15
```

### CSV Template

Create a CSV file with these columns:

```csv
type,identifier,monthly_token_limit,daily_token_limit,enforcement_mode,enabled
user,alice@example.com,300M,15M,alert,true
user,bob@example.com,200M,,block,true
group,engineering,500M,25M,alert,true
default,default,225M,8M,alert,true
```

**Required columns:** `type`, `identifier`, `monthly_token_limit`

**Token format:** Supports `K` (thousands), `M` (millions), `B` (billions), e.g., `300M` = 300,000,000 tokens

### Typical Workflow

1. **Initial setup from HR system:**
   ```bash
   # Export user list from HR, create CSV
   gip quota import users.csv --auto-daily --update
   ```

2. **Backup before changes:**
   ```bash
   gip quota export backup-$(date +%Y%m%d).json
   ```

3. **Cross-environment sync:**
   ```bash
   # Export from staging
   gip quota export policies.json --profile staging

   # Import to production
   gip quota import policies.json --profile production --update
   ```

See [CLI Reference](CLI_REFERENCE.md#quota-export-export-policies) for full documentation.

## Troubleshooting

### Quick Checks

```bash
# View Lambda logs
aws logs tail /aws/lambda/gip-quota-monitor --follow

# Query user quotas
aws dynamodb scan --table-name UserQuotaMetrics \
  --projection-expression "email, total_tokens, daily_tokens"

# List quota policies
aws dynamodb scan --table-name QuotaPolicies \
  --filter-expression "sk = :current" \
  --expression-attribute-values '{":current": {"S": "CURRENT"}}'
```

### Common Issues

- **No alerts**: Verify SNS subscriptions are confirmed and EventBridge rule is enabled
- **Missing users**: Check JWT tokens include email claim
- **Wrong policy applied**: Verify group claims are present in JWT tokens
- **Groups not detected**: Check that `ENABLE_FINEGRAINED_QUOTAS` is set to `true`

For detailed monitoring setup, see the [Monitoring Guide](MONITORING.md).

## Cost Considerations

**Estimated monthly costs for <1000 users: $2-10**
- Lambda: ~2,880 invocations x $0.0000002 = $0.58
- DynamoDB: Pay-per-request for user count x 2,880 operations
- SNS: $0.50 per million notifications
- KMS key for the encrypted alert topic: $1.00/month per key plus request charges (see [Cost Estimates](COST_ESTIMATES.md#sns-alert-topic-encryption-keys))
- CloudWatch Logs: Standard retention pricing
- QuotaPolicies table: Minimal cost (policies rarely change)

## Data Schema

### UserQuotaMetrics Table

**User Totals**: `PK: USER#{email}`, `SK: MONTH#{YYYY-MM}`
- Attributes: `total_tokens`, `daily_tokens`, `daily_date`, `input_tokens`, `output_tokens`, `cache_tokens`, `groups`, `last_updated`, `email`
- Server-side metering attributes (additive, only when the metering stack is deployed): `server_total_tokens`, `server_input_tokens`, `server_output_tokens`, `server_cache_read_tokens`, `server_cache_write_tokens`, `server_estimated_cost`, `server_daily_tokens`, `server_daily_cost_usd`, `server_daily_date`, `server_last_updated`, `server_regions`
- TTL: End of following month

**Dedup Markers** (metering stack only): `PK: DEDUP#{requestId}`, `SK: DEDUP`
- Written with a conditional PutItem before accrual so retried log batches never double count
- Invalid records are rejected before marker construction and never commit a marker
- TTL: 24 hours

**Alert History**: `PK: ALERTS`, `SK: {YYYY-MM}#ALERT#{email}#{type}#{level}[#{date}]`
- Attributes: `sent_at`, `alert_type`, `alert_level`, `usage_at_alert`, `policy_info`
- TTL: 60 days

### QuotaPolicies Table

**Policy Records**: `PK: POLICY#{type}#{identifier}`, `SK: CURRENT`
- Attributes: `policy_type`, `identifier`, `monthly_token_limit`, `daily_token_limit`, `warning_threshold_80`, `warning_threshold_90`, `enforcement_mode`, `enabled`, `created_at`, `updated_at`, `created_by`

**GSI: PolicyTypeIndex**
- PK: `policy_type` (user, group, default)
- SK: `identifier`
- Enables efficient queries like "list all group policies"

## Migration from Basic Quotas

If you're upgrading from the basic quota system (single global limit):

1. Deploy the updated CloudFormation stack (adds QuotaPolicies table)
2. Existing UserQuotaMetrics data continues working (new fields are nullable)
3. Set `EnableFinegrainedQuotas: true` in stack parameters
4. Optionally create a default policy to maintain previous behavior:
   ```bash
   gip quota set-default --monthly-limit 225M
   ```
5. Gradually add group/user policies as needed

**No breaking changes** - this is an enhancement that's opt-in through policy creation.

<a id="access-blocking-phase-2"></a>

## Access Blocking

When `enforcement_mode` is set to `"block"` for a policy, the system will deny credential issuance when a user exceeds their quota limits.

### How Blocking Works

1. **Quota Check API**: A real-time API endpoint checks user quota before credential issuance
2. **Enforcement Point**: The credential provider calls the quota check API after OIDC authentication
3. **Block Triggers**: Access is blocked when:
   - Estimated monthly cost ≥ monthly_cost_limit (if configured)
   - Monthly token usage ≥ monthly_token_limit (if configured)
   - Estimated daily cost ≥ daily_cost_limit (if configured)
   - Daily token usage ≥ daily_token_limit (if configured)

   The monthly limits block only when the policy's monthly enforcement is `block` (`--enforcement block`), and
   the daily limits only when its daily enforcement is `block` (`--daily-enforcement block`).

### Configuring Blocking

Enable blocking for a policy:

```bash
# Set user policy with blocking enabled: a dollar budget (recommended)
gip quota set-user john.doe@company.com --monthly-usd 10 --enforcement block

# Or a token limit
gip quota set-user john.doe@company.com --monthly-tokens 10M --enforcement block

# Set group policy with blocking
gip quota set-group engineering --monthly-usd 200 --enforcement block

# Set default with blocking
gip quota set-default --monthly-usd 50 --enforcement block
```

### Admin Override (Unblock)

Administrators can temporarily unblock users who have exceeded their quota:

```bash
# Unblock for 24 hours (default)
gip quota unblock john.doe@company.com

# Unblock for 7 days
gip quota unblock john.doe@company.com --duration 7d

# Unblock until end of month (quota reset)
gip quota unblock john.doe@company.com --duration until-reset

# With reason
gip quota unblock john.doe@company.com --duration 24h --reason "Urgent project deadline"
```

The unblock record expires automatically and is cleaned up by DynamoDB TTL.

### Error Handling: Fail-Open vs Fail-Closed

By default, quota-enabled clients use **fail-closed** behavior: if the quota check API is unavailable, access is denied. This keeps spending controls enforceable during quota API, authorizer, or network failures. Admins can explicitly opt into fail-open for break-glass availability scenarios.

Configure fail mode in your profile config:

```json
{
  "quota_fail_mode": "closed" // Deny on error (default)
  // OR
  "quota_fail_mode": "open"   // Explicit break-glass: allow on error
}
```

The 15-minute Lambda monitoring job continues to run regardless, so alerts will still be sent even if real-time checks fail.

> How this fail mode composes with the rest of the platform (collector outages, metering, apps gateway) is mapped in [FAILURE_POSTURE.md](FAILURE_POSTURE.md); operator procedures are in [RUNBOOKS.md §3](RUNBOOKS.md#3-quota-subsystem-failure).

### Quota Check API

The Quota Check API is a secured HTTP endpoint that validates user quotas before credential issuance.

#### API Security

The API requires JWT authentication using your OIDC provider's tokens:

> **IAM Identity Center users**: Quota enforcement uses IAM SigV4 authentication instead of JWT. The credential-process signs the quota API request with SigV4 (`execute-api` service). API Gateway validates IAM credentials, and the quota Lambda takes the user from the session name of an IAM Identity Center role (`arn:aws:sts::ACCOUNT:assumed-role/AWSReservedSSO_<permission set>_<suffix>/user@company.com`), which Identity Center sets to the username, and only when the caller's ARN is such a session ARN in full. Any other IAM caller, such as another role, whose caller picks the session name, or an IAM user, resolves no user and is denied (`missing_identity`). The response carries the unblock expiry but not who unblocked the user or why. Same per-user DynamoDB lookup and enforcement as OIDC. See [IAM Identity Center Setup](providers/iam-identity-center-setup.md) for details.

- **Authentication**: JWT token in `Authorization: Bearer <token>` header (OIDC) or SigV4-signed request (IDC)
- **Validation**: API Gateway JWT Authorizer validates the token against your OIDC provider
- **User Identity**: Email and group membership extracted from validated JWT claims (no query parameters)

This ensures:
- Only authenticated users can check quotas
- User identity cannot be spoofed (claims come from validated JWT)
- No additional credentials needed (uses same OIDC token from auth flow)

#### Deployment Configuration

When using `gip deploy quota`, the OIDC configuration is **automatically passed** from your profile settings (configured during `gip init`). The profile schema does not expose external quota-alert topic fields; use a manual CloudFormation deployment or update when reusing a customer-owned topic.

For manual CloudFormation deployments, provide your OIDC configuration:

```bash
aws cloudformation deploy \
  --stack-name gip-quota \
  --template-file quota-monitoring.yaml \
  --parameter-overrides \
    OidcIssuerUrl="https://company.okta.com" \
    OidcClientId="your-client-id" \
    AlertTopicArn="arn:aws:sns:us-east-1:123456789012:quota-alerts" \
    AlertTopicKmsKeyArn="arn:aws:kms:us-east-1:123456789012:key/00000000-0000-0000-0000-000000000000" \
    # ... other parameters
```

Omit both alert parameters to create the stack-owned encrypted topic. For an
unencrypted external topic, provide `AlertTopicArn` and leave
`AlertTopicKmsKeyArn` empty. For an encrypted external topic, provide the full
KMS key ARN; aliases are not accepted.

The OIDC parameters must match your credential provider configuration:
- `OidcIssuerUrl`: Your identity provider's issuer URL (e.g., `https://company.okta.com` for Okta)
- `OidcClientId`: The client ID configured in your identity provider

After deploying, get the API endpoint from stack outputs:

```bash
# Get quota check API endpoint
aws cloudformation describe-stacks --stack-name <quota-stack-name> \
  --query 'Stacks[0].Outputs[?OutputKey==`QuotaCheckApiEndpoint`].OutputValue' \
  --output text
```

Configure the endpoint in the packaged credential provider `config.json`. The
end-user file uses a nested `profiles` object:

```json
{
  "profiles": {
    "gip": {
      "quota_api_endpoint": "https://xxx.execute-api.us-east-1.amazonaws.com"
    }
  }
}
```

#### API Responses

| Scenario | HTTP Status | Response |
|----------|-------------|----------|
| No/invalid JWT | 401 | Unauthorized (API Gateway rejects) |
| Valid JWT, quota OK | 200 | `{"allowed": true, ...}` |
| Valid JWT, quota exceeded | 200 | `{"allowed": false, "reason": "monthly_exceeded", ...}` |
| Valid JWT, missing email claim | 200 | `{"allowed": true, "reason": "missing_email_claim"}` (fail-open) |

### Enforcement Timing

**Important**: Quota enforcement occurs at credential issuance time — every time the credential-process exchanges tokens for AWS credentials. This includes both browser re-authentication and silent refresh (via stored refresh_token).

With silent refresh enabled (default since June 2026), the credential-process automatically renews credentials without browser interaction. Quota is checked on each renewal, so enforcement gaps are bounded by the STS session duration, not by how often the user sees a browser prompt.

#### Example Timeline (1-hour STS session, silent refresh)

```
09:00 - User authenticates via browser, quota check passes (at 50%)
09:00 - AWS credentials issued, valid for 1 hour
10:00 - Credentials expire, silent refresh triggers
10:00 - Quota check passes (at 80%), new credentials issued
11:00 - Silent refresh triggers again
11:00 - Quota check BLOCKS access (user exceeded limit)
```

The enforcement gap equals the STS session duration that the client requested, regardless of refresh_token lifetime. For Direct STS, the federated role's `MaxSessionDuration` caps that request, and `gip deploy auth` sets it to the profile's `max_session_duration`.

#### Recommendation for Tight Enforcement

Reduce `max_session_duration` when blocking is enabled. It sets the duration that credential-process requests and, after `gip deploy auth`, the Direct STS role's `MaxSessionDuration`, so a modified client can't get a longer session either. Lower it in this order: update the profile (`gip init`), run `gip package` and distribute the new package, then run `gip deploy auth`. A client still on an older package requests the old duration, and STS rejects that request once the role is lowered; `gip deploy auth` prints a warning when it lowers the role. Sessions issued before the redeploy keep their expiry.

| Session Duration | Enforcement Gap | Use Case |
|------------------|-----------------|----------|
| 12h (default) | Up to 12 hours | Alert-only mode |
| 4h | Up to 4 hours | Moderate enforcement |
| 1h (recommended) | Up to 1 hour | Strict cost control |

`gip package` writes the value into each client's `config.json`:

```json
{
  "profiles": {
    "gip": {
      "max_session_duration": 3600,
      "quota_api_endpoint": "https://xxx.execute-api.us-east-1.amazonaws.com"
    }
  }
}
```

**Trade-off**: Shorter sessions mean more frequent credential renewals, but provide tighter quota enforcement. Renewals are silent while a cached ID token or refresh token is valid; otherwise the user signs in again in the browser.

## Sidecar Bypass Detection

In sidecar mode, per-user token usage is measured from telemetry the local OTEL
sidecar sends to CloudWatch. If a developer stops the sidecar on their machine,
their usage stops being counted — so the quota check never sees them exceed a
limit, even though they can still invoke Bedrock. This is an inherent property
of client-side telemetry.

Sidecar bypass detection is an **opt-in detective control** that surfaces this.
It does not block access; it reports which users are invoking Bedrock without
reporting telemetry, so administrators can follow up.

Stopping the sidecar is not the only gap. The user identity on sidecar telemetry
is client-asserted, so a user can also send usage under another user's email
and push that user over quota. Bypass detection does not catch this; see
[Current Limitations](#current-limitations).

### How It Works

A scheduled Lambda (`gip-bypass-detection`) runs every 15 minutes and:

1. Queries **CloudTrail** for Bedrock invocation events (`InvokeModel`,
   `InvokeModelWithResponseStream`, `Converse`, `ConverseStream`) in the last
   window. These are logged as CloudTrail **management events** — captured by
   default, with no trail or data-event charges. The caller's email is read from
   the assumed-role session name (`assumed-role/<role>/<email>`), making this a
   tamper-resistant source of Bedrock activity. The assumed-role session name
   identifies who only when it is server-derived or cryptographically bound;
   unbound Direct STS session names are client-asserted.
2. For each of those (typically few) active users, does a single DynamoDB
   `GetItem` point read on their `UserQuotaMetrics` record and checks whether
   `last_updated` falls within the window. This scales with the number of
   *active* users, not the total user count — no full-table scan.
3. A user active in CloudTrail whose record is missing or stale has a
   stopped/bypassed sidecar.
4. Publishes CloudWatch metrics under the `GIP/SidecarHealth` namespace
   (`SidecarStopped` per user, `SidecarStoppedUserCount` aggregate) and sends an
   SNS alert (via the existing quota alert topic) listing affected users.

### Configuration

Disabled by default (opt-in). Enable during `gip init` (sidecar mode only) or
via the `EnableBypassDetection` parameter on the quota stack. In central mode the
collector runs server-side (users cannot stop it), so this control is disabled
automatically.

```bash
# Enable during init
gip init  # Select "Yes" for bypass detection when prompted (sidecar mode)

# Or enable on existing deployment
gip deploy quota --parameters EnableBypassDetection=true
```

| Parameter | Default | Description |
| --- | --- | --- |
| EnableBypassDetection | false | Enable sidecar bypass detection (sidecar mode) |
| BypassDetectionLookbackMinutes | 15 | Detection window; should match the detection schedule |

### Limitations

- **Detective, not preventive.** It reports bypass; it does not block Bedrock.
  For tamper-resistant counts, enable
  [Server-Side Metering](#server-side-metering-tamper-proof-usage) — its drift
  alerts subsume bypass detection with better precision once proven.
- Relies on Bedrock runtime calls being present in CloudTrail management events
  (the default). Detection lag is one schedule interval (15 minutes).
- Alerts fire every schedule interval (15 min) while bypass is active. To reduce
  notification frequency, create a CloudWatch Alarm on `SidecarStoppedUserCount`
  with a longer evaluation period (e.g., 1 hour) instead of relying on raw SNS.

## Current Limitations

- Quotas reset on calendar month/day (UTC timezone)
- Requires email claim in JWT tokens, or email as IAM session name for Identity Center users (see [IAM Identity Center Setup](providers/iam-identity-center-setup.md))
- Group membership requires JWT group claims from identity provider (not available for IDC users — user-level policies only)
- Enforcement only at credential issuance (see [Enforcement Timing](#enforcement-timing) for mitigation)
- **`gip quota usage` and the quota alerts show the client figure.** With `metering_mode: max`, a block is decided on the higher of the client and the server figure, so a user can be blocked while `gip quota usage` shows less than the limit, or nothing for a user with no client telemetry, and the quota monitor alerts on the client figure. Observed in the run recorded as [LV-20](LIVE_VALIDATION.md#lv-20-the-2026-12-release-as-an-upgrade-validate-quota-units-guardrail-scope): 2,937% shown for a block at 11,077%, and $0.00 for a block at 221%. The enforced figure is in the block message, which credential-process prints and `gip validate --quota` repeats, for a user over a blocking limit. See [Shadow vs Max Mode](#shadow-vs-max-mode).
- **With `credential_storage: session` (the default), a new Claude Code session does not re-check the quota** while `~/.aws/credentials` holds the profile's credentials, because an AWS SDK uses those keys without running credential-process. Observed once, in the configuration recorded as [LV-20](LIVE_VALIDATION.md#lv-20-the-2026-12-release-as-an-upgrade-validate-quota-units-guardrail-scope): the first prompt after a block was answered, and the block took effect when the sidecar collector ran credential-process for its own profile. By the code and not run: without a sidecar, a blocked user keeps working until those credentials expire. What an administrator can do today: lower `max_session_duration` ([Recommendation for Tight Enforcement](#recommendation-for-tight-enforcement)); `credential_storage: keyring` makes an AWS SDK run credential-process when a new session starts, by the code and not live-tested. See [Periodic Quota Re-Check](#periodic-quota-re-check).
- **Sidecar attribution is client-asserted, in both directions.** In sidecar mode the `user.email` on telemetry comes from the developer's own machine (the local collector copies it from request headers), and the developer's federated role may write OTLP metrics to the account's CloudWatch dataset. A user with valid credentials can therefore report usage under another user's email: hide their own usage, or inflate a colleague's and push them over quota so that the colleague is blocked. `max` metering mode does not prevent the second case, because it enforces the larger of the client and server figures. For enforcement that must resist this, use central mode, where the collector takes `user.email` from the ALB-validated JWT, with [server-side metering](#server-side-metering-tamper-proof-usage) and `SessionNameBinding=email`, so that the server figure is charged to the user the token names (without binding, the session name the metering processor keys on is client-asserted). Central mode doesn't grant that direct dataset write: the auth templates allow `AllowCloudWatchOtlpMetrics` only when `MonitoringMode=sidecar`, which `gip deploy` sets from the profile.

## CoWork 3P Usage Counting

The GIP credential-process/MDM path treats CoWork service-token telemetry as
aggregate-only. It is not counted toward individual `gip quota` records. When
quotas are enabled, the credential process still checks quota when it refreshes
Desktop's AWS credentials, but GIP does not claim that aggregate Desktop
telemetry is mapped back to the user. To count Desktop usage per user, use
[server-side metering](#server-side-metering-tamper-resistant-counts) in `max`
mode, with Direct STS federation and `SessionNameBinding=email`, or the Claude
Apps Gateway below; neither is live-tested with Claude Desktop.
`gip cowork generate`, and `gip init` when Claude Desktop support is enabled,
print this as a note, except for sign-in type `none`, which has no per-user
budgets.

Claude Apps Gateway deployments use the upstream gateway's own per-request
spend controls and telemetry contract. See the exact pinned source under
`vendor/aws-samples/anthropic-on-aws/` (materialize it with
`scripts/fetch-claude-apps-gateway.sh`); GIP does not read the gateway's spend
or telemetry data. Server-side metering reads Bedrock invocation logs instead,
so gateway calls can reach the quota tables; see
[Traffic through Claude Apps Gateway](#traffic-through-claude-apps-gateway).

## Data Latency

Different data paths have different latency characteristics:

| Data path | Latency | Use case |
| --- | --- | --- |
| Quota enforcement (DynamoDB) | ~1-5 seconds | Real-time quota checks |
| CloudWatch metrics/dashboards | ~1-5 minutes | Live operational monitoring |
| Analytics (Firehose → S3 → Athena) | Up to 15 minutes | Historical reporting, cost analysis |

The analytics pipeline uses Kinesis Firehose with a configurable buffer interval
(`FirehoseBufferInterval` parameter, default 900 seconds / 15 minutes). Firehose
accumulates records before flushing to S3 to reduce cost and API calls.

To reduce analytics latency, lower the buffer interval (minimum 60 seconds) at
the cost of more frequent S3 writes:

```bash
gip deploy analytics --parameters FirehoseBufferInterval=60
```

<a id="server-side-metering-tamper-proof-usage"></a>

## Server-Side Metering (Tamper-Resistant Counts)

Client telemetry can be suppressed (stop the sidecar, edit the exporter).
Server-side metering adds a second, service-generated count source: **Amazon
Bedrock model invocation logging**, emitted by the Bedrock service itself —
users' IAM policy grants only `bedrock:InvokeModel*`, so they cannot disable
it. The counts are tamper-resistant; Direct STS per-user attribution is trusted
only when the session name is cryptographically bound. Design:
`assets/docs/designs/server-side-metering-design.md` (Phase 1
implemented: shadow + max modes; strict mode deferred to Phase 3).

### How It Works

Per allowed Bedrock region, an optional stack (`quota-metering.yaml`) deploys:

1. A **Bedrock invocation logging configuration**. When this stack creates the
   singleton, all five data-delivery options are OFF, so its records retain
   metering metadata without prompt or completion bodies. If a per-account,
   per-region configuration already exists, the stack fails closed unless
   `AdoptExistingConfig=true`, which `gip deploy metering` passes when the
   profile sets `metering_adopt_existing_config` (see
   [Adopting an existing logging configuration](#adopting-an-existing-logging-configuration)).
   Before attaching a subscription filter, adoption verifies that the
   configuration delivers to CloudWatch Logs and that Bedrock's text, image,
   embedding, video, and audio data-delivery flags are all disabled. A
   content-bearing configuration is rejected without modification; a
   metadata-only configuration is preserved unchanged. If
   your existing configuration delivers prompt or response content, run the
   sample in a dedicated inference account, or skip server-side metering and use
   CUR 2.0 IAM-principal cost allocation for per-user cost after the fact
   ([COST_ATTRIBUTION.md](COST_ATTRIBUTION.md)).
2. A CloudWatch **log group** (30-day retention) + **subscription filter**.
3. A **processor Lambda** that maps `identity.arn` → email (assumed-role
   session name, same parse as the quota API) for sessions of the roles in
   `AttributedRoles` only (see [Identity Caveats](#identity-caveats)), prices tokens with the shared
   Bedrock rates, **dedupes on `requestId`** (conditional `DEDUP#` marker,
   24 h TTL — retries and DLQ redrives never double count), and accrues
   additive `server_*` attributes onto the same `UserQuotaMetrics` month item
   via a cross-region `UpdateItem`. Failed batches land in an SQS DLQ; alarms
   cover processor errors, rejected invalid records, DLQ depth, the Bedrock
   `ModelInvocationLogsCloudWatchDeliveryFailure` metric, and any
   `bedrock-mantle` endpoint usage (see
   [Endpoint Scope](#endpoint-scope-bedrock-runtime-only-mantle-tripwire)).
   Malformed records, records missing a request ID, invalid token counts, and
   records whose total token count is zero are rejected before deduplication.
   Each rejection writes a structured content-free error log, and each affected
   batch emits the `GIP/Metering` `InvalidRecords` metric. The
   `MeteringInvalidRecordsAlarm` fires on any rejected record. Invalid records
   never commit `DEDUP#` markers, so corrected records remain replayable.

### Enabling

```yaml
# In an answers file consumed by gip init --from-file
metering:
  enabled: true
  mode: shadow   # or max
```

```bash
gip deploy metering   # deploys one stack per region in allowed_bedrock_regions
```

Requires the quota stack to be deployed first (metering accrues into its
table); the deploy skips with a warning otherwise. With cross-region
inference, invocation logs stay in the **source** region, so instrumenting
`allowed_bedrock_regions` gives full coverage. Profiles without
`allowed_bedrock_regions` set are metered in the primary region only — narrow
the region list for full coverage.

### Adopting an existing logging configuration

Use adoption only when the account already has a metadata-only invocation
logging configuration that delivers to CloudWatch Logs. Set it in the answers
file, or answer Yes to the `gip init` question that appears when metering and
quota monitoring are enabled (default No, or the current value on a re-run):

```yaml
metering:
  enabled: true
  adopt_existing_config: true   # profile field metering_adopt_existing_config, default false
```

`gip deploy metering` then passes `AdoptExistingConfig=true` to the stack in
every metered region. What the stack does:

| Event | Behavior |
| --- | --- |
| Create, a configuration exists (delivering anywhere but `/aws/bedrock/gip-metering`) | Leaves the configuration unchanged and subscribes the metering processor to its log group. Fails without changing anything if a data-delivery flag is on or there is no CloudWatch Logs destination. |
| Create, no configuration | Creates and owns a metadata-only configuration, as it does without adoption. |
| Update, setting unchanged | The custom resource's properties don't change, so CloudFormation doesn't call it and the configuration isn't checked again. |
| Update, setting turned off after adopting | Fails and rolls back: the stack won't overwrite the adopted configuration. |
| Delete (`gip destroy metering`) | Removes the subscription filter and the stack's own log group, which adoption leaves unused. The adopted configuration and its log group stay in place. A configuration the stack created itself is deleted. |

The content check runs only when CloudFormation creates or updates the custom
resource. If someone later turns on content delivery in the adopted
configuration, the stack doesn't notice: the processor then receives records
with prompt and response content, and a failed batch keeps them in the
metering DLQ (14-day retention). The adopted log group also needs a free
subscription filter slot (CloudWatch Logs allows 5 per log group). If you
adopted with a hand-run CloudFormation deploy before this setting existed, set
it before the next `gip deploy metering`: when it's off, gip omits the
parameter, CloudFormation uses the template default (`false`), and the update
fails as in the "setting turned off after adopting" row.

### Shadow vs Max Mode

| Mode | Behavior |
| --- | --- |
| `shadow` (default) | Collect `server_*` figures and reconcile against client telemetry. **Enforcement is unchanged** - run this for at least 2 weeks to validate identity mapping before tightening. Cache-token fidelity was live-verified on 2026-08-14. |
| `max` | `quota_check` enforces on `max(client, server)` for monthly/daily tokens and cost. A stopped sidecar no longer reduces enforced usage; client figures still cover server-side collection gaps. Switch by setting `metering_mode: "max"` and redeploying the quota + metering stacks. **Required for ChatGPT Work and Codex users**: they emit no Claude Code OTEL metrics, so `shadow` enforces on a client figure of zero (live-verified 2026-10-02: the same over-budget user received credentials in `shadow` and was refused in `max`). |
| `strict` | **Not implemented** (Phase 3). Prerequisites: cache-token fidelity resolved, session-name binding hardened, coverage alarms quiet for a full billing cycle. |

In `max` mode, `gip quota usage` and the quota monitor's alerts show the client figure, not the enforced one:
`gip quota usage` reads only the client fields, and `quota_monitor` decides its 80%, 90% and 100% alerts on them and
records them as `usage_at_alert`. The enforced figure is in the block message (see
[Managing Policies with CLI](#managing-policies-with-cli)).

### Drift Alerts (Reconciliation)

Every 15 minutes `quota_monitor` compares month-to-date client vs server
totals per user and publishes a `MeteringDrift` metric (namespace
`GIP/Quota`, dimension `user.email`, in percent):
`drift = (client - server) / max(server, 1)` — a stopped sidecar drives drift
toward −100%. When `|drift| > 25%` **and** the server total exceeds 1M tokens
(noise floor; both read from the `DRIFT_ALERT_PERCENT` /
`DRIFT_MIN_SERVER_TOKENS` Lambda environment variables, which the stack doesn't
set or expose as parameters yet, so a hand-edited value can be lost on a stack
update), a `metering_drift` SNS alert goes
to the existing quota alert topic (deduped per user per month like other
alerts). This catches both sidecar stoppage and OTEL pipeline bugs.

### Cache-Token Fidelity

Bedrock's documented `input.inputTokenCount` **excludes** cache read/write
tokens, so the processor separately **captures fields matching
`cache.*token` (case-insensitively) only within the service-owned `input`,
`output`, and their nested `usage` blocks, records them raw, and logs the
observed key names** — this excludes caller-controlled metadata while
covering all the spellings AWS documents
(`cacheReadInputTokenCount`, `cacheReadInputTokens`,
`cache_read_input_tokens`, and their write/creation counterparts), counting
alternate spellings of the same quantity once. LV-5 resolved this positively
on 2026-08-14: metadata-only logs exactly matched the client usage blocks for
cache write (7,613 tokens), cache read (7,613 tokens), input, and output.

### Identity Caveats

- The processor maps a session to a user only when its role is in the stack's
  `AttributedRoles` list; any other role's usage lands under
  `USER#UNATTRIBUTED#<role>`, whatever its session name. A record whose
  `identity.arn` is not, in full, an STS assumed-role session ARN (an IAM
  user's, for example) lands under `USER#UNATTRIBUTED#unknown`. `gip deploy metering`
  builds the list from the auth stack's federated role for OIDC, or
  `AWSReservedSSO_*` (every IAM Identity Center role) for IAM Identity Center,
  plus the role names in the profile's `metering_attributed_roles` (a list; an entry may end
  in `*` to match a name prefix). For OIDC it reads the federated role from the
  auth stack's `DirectSTSRoleArn` (or `FederatedRoleArn`) output, and stops,
  whatever the profile lists, when it can't read the auth stack, when the stack
  has no such output, or, for a stack with `DirectSTSRoleArn`, when the
  profile's saved `federated_role_arn` names a different role. It also stops if
  it can't name any role. The
  parameter has no default, so the first hand-run update after the upgrade
  fails before it changes anything unless it passes the list; once the stack
  has a value, `aws cloudformation deploy` keeps it when the parameter is
  omitted. Name only roles whose session names users cannot
  choose: a gateway sets its own, and the Direct STS federated role needs
  `SessionNameBinding=email`.
- IAM Identity Center session names are server-derived and map cleanly.
  Identity Center sets the session name, the user's username, on every role
  it creates, so `AWSReservedSSO_*` charges a user for usage through any
  permission set they hold. An assumed-role ARN carries no path, so the
  processor can't tell an Identity Center role from a customer-created role
  whose name begins with `AWSReservedSSO_` at path `/`. AWS documentation
  doesn't say whether IAM accepts or rejects such a name. If it accepts one, a
  principal allowed to create that role (`iam:CreateRole`) and to assume it
  could have its sessions attributed by session name; none of the sample's
  roles grant IAM write access. Ruling it out would need the processor to read
  the role's path with `iam:GetRole`.
- Direct STS session names map syntactically, but are client-asserted unless
  `SessionNameBinding=email` is enabled. Server counts remain
  tamper-resistant either way; only binding makes the per-user label
  IdP-signed and STS-enforced. `SessionNameBinding=sub` binds the session
  name to the token's subject, which the processor cannot map to a user, so
  those sessions land under `USER#UNATTRIBUTED#<role>`.
- The bound `email` claim must be one users cannot change at will. In the
  sample's own Cognito user pool (`cognito-user-pool-setup.yaml`), `email` is
  a required attribute, so the app clients keep write access to it and a
  signed-in user can change their own address. The template sets
  `UserAttributeUpdateSettings.AttributesRequireVerificationBeforeUpdate` to
  `email`: a new address takes effect only after the user confirms a code sent
  to it, and until then the ID token keeps the old one. A pool deployed from an
  earlier version of the template gets this only through a stack update, and
  addresses changed before that update keep their value. With the setting, a
  user can't take a colleague's address, but can still move to another address
  they own, and where their mail system delivers sub-addressed mail
  (`name+tag@example.com`) to one mailbox, the addresses they own have no
  practical bound. Each move starts a usage row at zero for the new address,
  so every limit starts again: group and default policies count from zero, and
  a user policy set for the old address no longer applies. The options that
  address this reset are to watch for address changes, or to bind on a claim
  no app client may write (for example a custom attribute set by
  administrators and placed in the token by a pre-token-generation trigger,
  which the sample doesn't set up). Binding on `sub` would close it too, but
  metering can't map `sub` to a quota row, so `gip deploy` refuses `max` with
  it. With any other provider, binding `email` is only as strong as the
  provider's control over who can change that claim; for Entra ID, see the
  per-provider table in
  [ADR-0015](adr/0015-session-name-binding.md#per-provider-matrix). In `max`
  mode, `gip deploy` prints a notice for Cognito user pool profiles.
- **Cognito federation**: Cognito sets its own session name, so per-user
  mapping is impossible; usage aggregates under `USER#UNATTRIBUTED#<role>`
  (visible in the drift metric, never alerted).
- `SessionNameBinding` is not required to operate `shadow` or `max`, but without
  it those modes must not be described as tamper-resistant **per-user**
  enforcement. Binding remains a prerequisite for any future strict mode.

### Traffic through Claude Apps Gateway

Bedrock model invocation logging is a per-account, per-Region configuration,
and the processor reads every record in the log group it subscribes to.
`extract_identity()` in `metering_processor/index.py` keys a record by the
assumed-role session name in `identity.arn`, but only for roles in
`AttributedRoles` ([Identity Caveats](#identity-caveats)). Bedrock calls that the
gateway signs in an account and Region where this stack runs are therefore
metered like any other call. They reach a user's row only when the gateway's
role is named in the profile's `metering_attributed_roles` (for example
`"metering_attributed_roles": ["claude-gateway-bedrock-user"]`, then
`gip deploy metering`); otherwise they land under `USER#UNATTRIBUTED#<role>`.
For a named role, the row depends on the session name the gateway sets (gateway
[configuration reference](https://code.claude.com/docs/en/claude-apps-gateway-config#per-developer-aws-cost-attribution)):

| Gateway Bedrock upstream | Session name AWS records | Quota row the processor writes |
| --- | --- | --- |
| No `assume_role` | The gateway role's own session | `USER#UNATTRIBUTED#<role>`, unless the role is named and that session name contains `@` |
| `assume_role` without `session_name` | `claude-apps-gateway`, one session for every developer | `USER#UNATTRIBUTED#<role>` |
| `assume_role` with `session_name: email` | The developer's email | `USER#<email>`, the row that the same email's credential-process usage reaches |
| `session_name: email`, email with a character outside letters, digits and `_+,.@-` | The email with each such character written as `=XX` | A row keyed by the encoded name, which the quota API doesn't read for that user |
| `assume_role` with `session_name: sub` | The IdP `sub` | `USER#UNATTRIBUTED#<role>` unless the `sub` contains `@` |

The gateway signs the one-token fallback request for an abandoned request with
the shared `claude-apps-gateway` session even when `session_name` is set, so
that call reaches `USER#UNATTRIBUTED#<role>`. The gateway shortens a session
name longer than 64 characters to a prefix plus a hash; which row such a name
reaches has not been checked. `TestGatewaySessionAttribution` in
`source/tests/test_metering_processor.py` covers the processor's session-name
to row mapping for the email, shared-session, encoded-email and `sub` cases.
It does not cover the first row of the table, the quota API side of the
encoded-email row, or the 64-character case.

What that means in each mode:

- **`shadow`:** enforcement doesn't change. Gateway usage under
  `session_name: email` adds to that user's `server_*` token figures, and to
  `server_estimated_cost` except for calls through an application inference
  profile ARN, which are priced at 0 (see `max` below).
- **`max`:** `quota_check` takes `max(client, server)` separately for tokens
  and for cost, so that user's gateway usage counts toward their
  credential-process token budget and can block credential issuance on the
  direct path. For a cost budget, calls through an application inference
  profile ARN (the gateway's per-team route) don't count: the processor prices
  that `modelId` at 0 (`unpriced_aip` in `shared/pricing.py`), adds their
  tokens but nothing to `server_estimated_cost`, and logs a warning. `max`
  mode has no effect on the gateway, which enforces its own caps.
- **Drift, in either mode:** `quota_monitor` reconciles whenever `server_*`
  attributes exist, whatever the metering mode. It computes each user's
  month-to-date drift as `(client - server) / max(server, 1)` from the token
  totals and publishes it as `MeteringDrift`, and it raises a `metering_drift`
  alert when the absolute drift exceeds `DRIFT_ALERT_PERCENT` and the server
  total exceeds `DRIFT_MIN_SERVER_TOKENS` (`quota_monitor/index.py`). Usage
  that adds to the server total and not to the client total moves drift
  toward negative values. This sample does not read the gateway's telemetry
  ([CoWork 3P Usage Counting](#cowork-3p-usage-counting)), and whether a
  gateway client's telemetry can reach this sample's client figures has not
  been checked.
- **Unattributed rows** get the drift metric and never an alert, as for
  Cognito federation above.

Each metering stack reads the invocation logs of its own account and Region.
Within one account, `gip deploy metering` deploys a stack in every Region
listed in the profile's `allowed_bedrock_regions`, each writing to the quota
table in the profile's Region (`QuotaTableRegion`), so gateway calls in any of
those Regions reach the same quota table and the rows listed above. A profile with no
`allowed_bedrock_regions` is metered in its primary Region only. Gateway calls
in a Region with no metering stack are not metered. Calls signed in another
account, including through an `assume_role` target role there, are not metered
by this account's stacks; a metering stack deployed in that account writes
only to a quota table in its own account (`MeteringProcessorPolicy` in
`quota-metering.yaml`). A live end-to-end check is open:
[LV-19](LIVE_VALIDATION.md#lv-19-claude-apps-gateway-traffic-in-server-side-metering).

### ChatGPT Work and Codex (OpenAI models on bedrock-runtime)

With `AllowOpenAIModels=true` ([ADR-0037](adr/0037-openai-models-on-bedrock-runtime.md)),
ChatGPT Work and Codex call the bedrock-runtime Responses API. Each call writes
a metadata-only invocation log record with `operation: Responses`, the CRIS
profile ARN as `modelId`, the caller's assumed-role ARN, and
`inputTokenCount`, `cacheReadInputTokenCount`, `cacheWriteInputTokenCount` and
`outputTokenCount` (live-verified 2026-10-02 in `eu-central-1`, including a
cache read on a resumed session). The processor prices them with the OpenAI
families in `shared/pricing.py`: Global (`global.`) and US Geo (`us.`) rates
from the model cards, long-context rates above 272K input-side tokens, and the
GPT-6 Astra US Geo rate (the highest Standard-tier rate in `shared/pricing.py`)
with a WARNING for OpenAI IDs without a configured rate. Rates are Standard tier
only: requests on a premium tier such as Ultrafast are under-metered (see the
model cards), and other Geo prefixes such as `in.` or `us-gov.` are metered at
the US Geo rate with a WARNING. That is below the GovCloud card rates (for
example GPT-5.6 Terra: $2.70 input and $16.20 output per 1M tokens in GovCloud,
$2.20 and $13.20 on US Geo), so `us-gov.` usage is under-metered. There is no
separate GovCloud pricing family: the GPT-5.6 Terra and Luna `us-gov.` IDs
resolve to the `openai-gpt-5-6-<model>-us` and `-us-long` families, so a
GovCloud deployment overrides those keys with the GovCloud card rates through
`BEDROCK_PRICING_RATES_JSON`, giving all four rates (`input`, `output`,
`cache_read`, `cache_write`): a partial entry keeps the US Geo values for the
rest. The variable is not a stack parameter; set it on the metering processor
Lambda function.

For budgets that block ChatGPT Work users:

- `metering.mode: max` (see the table above). The live run used a $0.03
  per-user limit: at $0.041 metered spend (136.8%) the credential-process
  refused issuance on both the cached-credential re-check and a fresh login, and
  raising the limit unblocked the user.
- `enable_finegrained_quotas: true` for per-user and per-group policies, and
  `--enforcement block` on `gip quota set-user` / `set-group` (the CLI default
  is `alert`).
- `SessionNameBinding=email` so the per-user label is IdP-signed and maps to
  the user's quota row. `gip deploy` refuses `metering.mode: max` without it
  (`sub` is IdP-signed too, but metering files it under
  `UNATTRIBUTED#<role>`, so the user is never blocked).

Expected side effect: client telemetry for a ChatGPT-Work-only user is zero, so
once the user passes `DRIFT_MIN_SERVER_TOKENS` (default 1M tokens) in a month,
reconciliation raises one `metering_drift` alert for that user that month.

Enforcement still happens at credential issuance ([ADR-0009](adr/0009-enforcement-at-credential-issuance.md)).
In the live run Codex CLI invoked `credential_process` at every process start,
so the 30-minute cached re-check applies, but a session that is already
running keeps its STS credentials until they expire (`max_session_duration`,
12 hours by default for direct federation). Size the per-user limit and
`max_session_duration` for that overshoot.

### Endpoint Scope: bedrock-runtime Only (Mantle Tripwire)

Server-side metering covers the `bedrock-runtime` endpoint only. The
`bedrock-mantle` endpoint (OpenAI-compatible Responses/Chat Completions +
Anthropic Messages APIs) produces **no model invocation log events**, its
CloudWatch metrics carry no user identity (only a `Project` dimension), and
its inference calls are CloudTrail *data* events — invisible to the sidecar
bypass detection above. Per-user Mantle metering is therefore **deferred**
(see [ADR-0022](adr/0022-mantle-metering-deferred-tripwire.md)); governed
credentials carry an explicit `DenyBedrockMantleEndpoint` IAM statement
instead (fail-closed until metering parity exists). IAM Identity Center users
get the deny only from their permission set
([setup guide](providers/iam-identity-center-setup.md#chatgpt-work-and-codex-openai-models)).

As a fail-visible backstop, each metering stack includes a
`MantleEndpointUsageAlarm`: a Metrics Insights alarm on
`SELECT SUM(Inferences) FROM "AWS/BedrockMantle"` that fires on **any** Mantle
inference in that account/region — since governed credentials are denied and
metering cannot see Mantle, any datapoint means unmetered use, from ungoverned
credentials or from a permission set without the deny. It notifies
the stack's `AlarmTopicArn` when set (otherwise console/dashboard-visible
only). If it fires: CUR mantle usage types (`*-mantle-*-tokens-*`) confirm
ungoverned Mantle spend at account granularity; to identify the caller, enable
a CloudTrail data-event trail for `AWS::BedrockMantle::Project` (principal-level
CUR attribution for Mantle is announced but not yet shipped), then
revoke or scope the offending credentials. Org-wide, the SCP backstop in
[MULTI_ACCOUNT.md](MULTI_ACCOUNT.md) (SCP-2) denies `bedrock-mantle:*`
preventively.

The alarm path was live-verified in `us-east-1` on 2026-08-14: a controlled
Mantle call produced an `OK` to `ALARM` transition, and the alarm returned to
`OK` after calls stopped.

## Future Enhancements

- **Strict metering mode (Phase 3)**: enforce on server-side figures only —
  see the prerequisites in `assets/docs/designs/server-side-metering-design.md`.
- **Metering coverage check**: compare regions seen in CloudTrail against
  `server_regions` and alarm on gaps (design §7.5).
- **Quota reporting**: Generate usage reports across all users

## Integration Points

- **Dashboard**: Shares DynamoDB metrics table and OTEL pipeline
- **Analytics**: Quota data available in Athena queries (see [Analytics Guide](ANALYTICS.md))
- **External Systems**: SNS topic supports webhooks, Lambda triggers, and third-party integrations
- **Identity Provider**: Group membership extracted from JWT claims

For complete monitoring setup and general telemetry information, see the [Monitoring Guide](MONITORING.md).
