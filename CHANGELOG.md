# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

Identifiers of the form `F-004` label individual fixes: the entry that carries
one describes the fix, and comments in the code and templates that implement
it use the same identifier. Short commit hashes in older entries refer to
development history from before the first public release, which is not part
of this repository.

## [Unreleased]

## [2.6.0] - 2026-12-11

The first numbered release in this changelog. Entries that were already
public before the number was assigned are part of it. The package version
before it was 2.5.2.

### Changed

- **`gip package` fails when a sidecar profile's collector cannot be built.**
  In sidecar mode a user's client telemetry reaches CloudWatch, and the quota
  monitor, only through the OTEL Collector sidecar (`otelcol`) that the package
  ships. When `gip package` could not build it (for example without Go, or
  without access to the Go module downloads), it printed a warning, then
  `✓ Package created successfully!`, and exited 0. It now still writes the rest
  of the package, prints no success line, and ends with exit code 1 and a
  message: machines installed from the package on the target platforms without
  a collector will send no client telemetry (when only some targets fail, the
  message names them and the ones that built, whose collectors stay in the
  package), and the ways forward are to fix the build and run again (a Go
  toolchain, and the downloads that `GOPROXY` names reachable, or the offline
  bundle of `gip package --prepare-offline`), to switch the profile to central
  monitoring, or to run again with the new option `--allow-missing-collector`,
  which keeps the earlier result and names itself in the warning. A failing
  `go version`, a Go older than 1.23, and a collector that fails to compile
  for one of the target platforms, now count as a failed build too; before,
  the command skipped the collector, or that platform's collector, with a
  warning and still reported success. Central-mode and IAM Identity Center
  zero-binary packages build no collector and are unchanged, as is a build
  that succeeds. See `gip package` in `assets/docs/CLI_REFERENCE.md`.
  Unit-tested; not live-tested.
  Upgrade: a script that packages a sidecar profile on a machine that cannot
  build the collector now gets exit code 1; add `--allow-missing-collector` to
  keep the earlier result.

- **Guardrail scope is an explicit choice (ADR-0038).** The enforced guardrail
  configuration belongs to the AWS account, one per Region, and an empty
  include list applies it to every in-scope model call there, including
  workloads that have nothing to do with this deployment. When guardrails are
  enabled, `gip init` now proposes an include list of foundation-model IDs
  built from the models the profile configures (the selected model, the tier
  defaults, `extra_models` entries, and the default ChatGPT Work and Codex
  model when `allow_openai_models` is true and its ID is within the documented
  `IncludedModels` pattern), asked
  after the model questions, and then asks separately whether to apply the
  guardrail to every model instead. The default is No; only Yes saves an empty
  list, recorded in the new profile field `guardrails_account_wide` (answers
  file: `guardrails.account_wide`, default false). `gip deploy guardrails`, and
  `gip deploy` with guardrails enabled (`--dry-run` and `--show-commands`
  included), now stop before any AWS call when the list is empty or holds `ALL`
  and the profile does not record that choice, and when the choice is recorded
  together with a list of models; the message names both ways out. `gip init
  --from-file` and `gip console` apply the same rule, the `--from-file`
  summary prints a `Guardrail scope:` line and, when the answers file gives no
  list, the notes the wizard prints with the proposal, and
  the console's Bedrock
  Guardrails module says which models it applies to. A model ID with a second
  dot, such as `openai.gpt-6.2-sol`, is outside the documented `IncludedModels`
  pattern, which allows one dot, and `gip` refuses it to stay within that
  pattern: such an OpenAI default is left out of the proposal with a note. In a
  direct call outside `gip`, the Bedrock API accepted such an ID
  (LIVE_VALIDATION LV-20). That ID was not tried through CloudFormation, whose
  early validation refused a cross-Region inference profile ID, which also has
  a second dot, on 2026-11-07, and whether such an entry guards the model's
  calls is not tested. `--show-commands` now prints
  `ModelIncludeList=` and `KmsKeyArn=` when they are unset, because
  `aws cloudformation deploy` keeps an omitted parameter's existing value on a
  stack that exists. The template is unchanged
  apart from the `ModelIncludeList` description and label: a direct
  CloudFormation deployment of `guardrails-enforcement.yaml` still defaults to
  every model, and for a non-empty list `gip deploy guardrails` passes the same
  parameters as before. `GUARDRAILS.md` opens with a scope callout and a note
  on quotas and on the Standard tier's cross-Region evaluation. Unit-tested.
  Run live in one configuration (LIVE_VALIDATION LV-20: generic OIDC with a
  Cognito user pool, Direct STS, eu-central-1, Classic tier): the stops before
  any AWS call with an empty list and, for `gip deploy guardrails --dry-run`,
  with `ALL`; the list `gip init --from-file` proposes and the notes under it;
  the refusal of a model ID with a second dot by `gip deploy guardrails
  --dry-run`; and a deployed list read back from the service. Not live-tested:
  everything else in this entry, including `gip console`, the wizard's scope
  questions, the every-model Yes, the refusal of `account_wide: true` together
  with a list, the refusal of a model ID with a second dot by the wizard and by
  `gip init --from-file`, the note for an OpenAI default that the proposal
  leaves out, `--show-commands` printing the two unset parameters, and the
  upgrade of a stack deployed earlier with an empty list.
  Upgrade: a profile with `guardrails_enabled: true` and an empty
  `guardrails_model_include_list`, which `gip deploy guardrails` deployed
  before, now stops there with exit code 1, and `gip deploy` stops before it
  deploys any stack. To keep every model in scope, add
  `"guardrails_account_wide": true` to the profile (or re-run `gip init` and
  answer Yes); to narrow it, set `guardrails_model_include_list`. An answers
  file with `guardrails.enabled: true` and no `model_include_list` now gets the
  proposed list instead of an empty one, so the next deploy narrows the
  guardrail to those models; add `guardrails.account_wide: true` to keep every
  model. An answers file with `guardrails.enabled: true` and an empty
  `model_include_list` (which `gip init --export-answers` writes for a profile
  with an empty list) or one that holds `ALL` is now refused by
  `gip init --from-file` with exit code 1, so a pipeline stops there, before
  any deploy; list the models or add `guardrails.account_wide: true`.
  That proposed list follows the installed version's model defaults, so
  a later upgrade of `gip` can change the deployed scope with no change to the
  answers file; write the list into the answers file to pin it
  (`gip init --export-answers` writes the profile's current list; profile
  fields that have no answers key are not in the export, see "Export
  round-trip" in `assets/docs/CLI_REFERENCE.md`).
  Re-running
  `gip init` on a profile that recorded the every-model choice asks again with
  the default No. Nothing already deployed changes until you deploy again.

- **`gip quota` prints every limit with its unit, and has unit-named limit
  flags.** Token limits read `Monthly limit: 1,000 tokens` (was `1.0K`) and
  dollar limits `Monthly budget: $50.00 (estimate)` (was
  `Monthly cost limit: $50.00`), in `set-user`, `set-group`, `set-default`,
  `show`, `list`, `usage` and the `import` summary, and only limits that are set
  are printed (a policy with no monthly limit of either kind reads
  `Monthly limit: none`): a dollar budget no longer comes with
  `Monthly limit: 0`, and
  `show` lists a policy's dollar budgets (it showed only token limits). The 80%
  and 90% rows of `show` appear only with a token limit. Every limit option's
  help names its unit. New flags `--monthly-usd`, `--daily-usd`,
  `--monthly-tokens` and `--daily-tokens` on `quota set`, `set-user`,
  `set-group` and `set-default` set the same limits as `--budget` (or
  `--monthly-cost-limit`), `--daily-budget` (or `--daily-cost-limit`),
  `--monthly-limit` and `--daily-limit`, which keep their meaning; giving a new
  flag together with its older name is refused. When `set-user` or `set-group`
  sets a monthly token limit with no monthly budget while the default policy is
  a dollar budget, a note says that the token limit replaces that budget for the
  user, or the group's members, only, with the `gip quota delete` command that
  reverts it (with `--profile` when given). The `gip init` review screen names
  the profile's limit in the same format, for example `Monthly budget: $50.00
  (estimate)`, followed by the enforcement. After a deploy, `gip deploy` prints
  the quota stack's default policy in that format, as the profile sets it,
  under `Default policy, as the profile sets it:`. `gip deploy quota` keeps a
  default policy that already exists, so with fine-grained quota policies a
  line under the rows says the one in force can differ and names
  `gip quota list --type default --profile <name>`. `gip init`
  asks the quota limit questions only after Yes to
  `Enable quota monitoring?` (OIDC) or `Enable quota enforcement?` (IAM Identity
  Center): OIDC asked them after No as well and saved the answers, and IAM
  Identity Center asked none, so its profiles got the token-mode defaults
  (300,000,000 tokens a month, no daily limit) instead of the wizard's $50
  monthly budget. A new profile saved with quota off now records the $50 budget,
  so a later run that turns quota on offers it. `gip cowork generate`, and
  `gip init` when Claude Desktop support is enabled (in the wizard and in the
  `--from-file` summary), print a note (not for
  sign-in type `none`) that Claude Desktop usage is not counted toward per-user
  budgets on the credential-process path, that the quota is checked when
  Desktop's credentials are refreshed when quotas are enabled, and the two ways
  to count it (server-side metering in `max` mode with Direct STS federation and
  `SessionNameBinding=email`, the Claude apps gateway; neither live-tested with
  Claude Desktop). `gip init` warns, in the wizard and in the `--from-file`
  summary, when a `global` cross-Region inference
  profile is chosen that the Region allow-list limits the endpoint called, not
  where inference runs, and `DEPLOYMENT.md` (Organization-Wide Enforcement) now
  carries the service control policy that denies global profiles, from the AWS
  documentation (not live-tested). The stored policy format, the quota API and
  enforcement are unchanged. Unit-tested. Run live in one configuration
  (LIVE_VALIDATION LV-20: generic OIDC with a Cognito user pool, Direct STS,
  fine-grained quota in cost mode, eu-central-1): `set-user` with tokens and
  with dollars, `show`, `list`, `usage`, the error for a daily limit without a
  monthly one, the note on a token limit that replaces the default budget (with
  `--profile`), the deploy summary (its heading, the limit and enforcement
  lines and the line on the policy in force), the `gip cowork generate` note
  and the wizard's `global` warning. Not
  live-tested: everything else in this entry, including `set-group`,
  `set-default`, `quota set`, `import`, the flags `--monthly-tokens`,
  `--daily-usd` and `--daily-tokens`, refusing a unit-named flag given together
  with its older name, `set-user` with no limit flag and no terminal, the
  review screen's quota row, the wizard's quota questions on the OIDC and IAM
  Identity Center paths, the $50 budget recorded with quota off, the Claude
  Desktop note of `gip init`, and both notes in the `--from-file` summary.
  Upgrade: a script that parses `gip quota` output must follow the new text.
  `list` renamed its columns `Monthly Limit` and `Daily Limit` to `Monthly` and
  `Daily`, and its cells read `1,000 tokens` or `$50.00 (estimate)` instead of
  `1.0K` or `0`. `show` rows `Monthly Token Limit` and `Daily Token Limit` are
  now `Monthly limit` and `Daily limit`, with `Monthly budget` and
  `Daily budget` for dollars. `usage` rows `Budget`, `Daily Budget`, `Tokens`,
  `Daily Tokens` and `Cost` are now `Monthly budget`, `Daily budget`,
  `Monthly tokens`, `Daily tokens` and `Monthly cost`, a missing limit reads
  `none`, and dollar amounts end in `(estimate)`. The `set-*` lines
  `Monthly cost limit:` and `Daily cost limit:` are now `Monthly budget:` and
  `Daily budget:`, and the error `--monthly-limit is required` names both kinds
  of flag. The `import` summary reads `- monthly limit 300M tokens` (was
  `- 300M`) and names no limit for a cost-only policy (was `- 0`). After a
  deploy, `gip deploy` prints `Monthly budget:` or `Monthly limit:` (and the
  daily ones) with their units and an `Enforcement:` line, under
  `Default policy, as the profile sets it:`, instead of
  `Monthly Limit: <n> tokens (<mode>)`, which read `0 tokens` on a dollar
  budget; with fine-grained quota policies a line under them names
  `gip quota list --type default --profile <name>`. The `gip init` review
  screen's quota row changed the same way, without that heading and line.
  `gip quota set-user <email>` with no limit flag now exits 1 without a terminal
  (CI, piped input) instead of asking for a budget, and
  `set-user <email> --daily-limit <N>` as the only limit flag exits 1 instead
  of asking for a dollar budget, as `set-group` and `set-default` already did. A
  script that drives the `gip init` prompts sees no limit question after No
  (OIDC) and the limit questions after Yes (IAM Identity Center);
  `gip init --from-file` saves the same limits as before, and its summary now
  ends with the two notes above when they apply. An IAM Identity Center profile
  that
  enabled quota enforcement with an earlier version holds those token-mode
  defaults: re-running `gip init` now offers them as the answers, and accepting
  the calculated daily limit adds one (11,000,000 tokens, alert) where the
  profile had none. A profile that an earlier version saved with quota off on
  the IAM Identity Center path, or with monitoring off, holds
  `quota_limit_type: token` and keeps it; choose `Cost-based` when `gip init`
  asks, to use a dollar budget.

- **Plugin marketplace instructions install from this repository.** The
  `/plugin marketplace add` commands, the `requiredMarketplaces` examples, the
  "Part of" banner and the issue links in `assets/claude-code-plugins/` named
  another repository, so following them installed that repository's plugins.
  They now name
  `aws-samples/sample-governed-generative-ai-inference-solution-on-amazon-bedrock`.
  If you added the marketplace from the old instructions, run
  `/plugin marketplace remove aws-claude-code-plugins` and add it again with the
  command in `assets/claude-code-plugins/README.md`. The manifest itself
  (`.claude-plugin/marketplace.json`) is unchanged. The plugin documents now
  count the 14 plugins that the manifest lists (they said 11) and show the
  confirmation line that `claude plugin marketplace add` prints in Claude Code
  2.1.340.
- **Shorter messages and description texts.** When OIDC or IAM Identity Center
  is not configured, the two `gip deploy` messages about quota monitoring no
  longer carry an issue pointer, and the
  `gip memory forget-user` help text no longer ends in a planning label. The
  rest of each text is unchanged. In the templates, the wording changed in the
  `memory-stack.yaml` description, its `EnableUserMemory` and `EnableOrgMemory`
  parameter descriptions and its gateway target's `Description`, the
  `skills-registry.yaml` `PublisherGroups` parameter description, and the note
  on the Claude Desktop (CoWork) telemetry dashboard (`cowork-dashboard.yaml`).
  A stack update of these three templates changes only text and replaces no
  resource: CloudFormation updates the gateway target and the dashboard in
  place (from the CloudFormation resource schemas, in which the changed
  properties are not create-only; not live-tested). The Lambda functions of
  `memory-stack.yaml`, `model-lifecycle.yaml`
  and `skills-registry.yaml` get new code that differs only in comments and
  docstrings. The metering processor of `quota-metering.yaml` and the quota
  check function of `quota-monitoring.yaml` get the same kind of comment
  changes; the metering processor and the quota monitor also carry the pricing
  change under Fixed below.
- The identity-provider tables in `QUICK_START.md` (the provider table and the
  auto-detect table) and `assets/docs/providers/README.md` have a Live-tested
  column taken from `LIVE_VALIDATION.md`: Amazon Cognito user pool
  `Yes (2026-08-14)`, listed first as the reference provider; generic OIDC
  `Partial` (run with a Cognito user pool as the provider); Okta, Microsoft
  Entra ID, Auth0, Google and IAM Identity Center `No`. The sentence that said
  any OIDC-compliant provider "works" now says it is expected to work, and the
  IAM Identity Center note says it has no live-validation run. The same wording
  is in the web-search note of `assets/docs/COWORK_3P.md`.
- The quota walkthrough in `QUICK_START.md` follows the wizard: it starts with
  "How do you want to limit usage?", shows the cost-based choice (the default,
  a $50 monthly budget per user) before the token-based one, and describes the
  sidecar bypass detection question. It says that these questions belong to
  OIDC sign-in. The wizard overview in the same file, the `gip init` summary in
  `assets/docs/CLI_REFERENCE.md` and the Configuration section of
  `assets/docs/QUOTA_MONITORING.md` describe the same questions.
- Dependency updates in `source/poetry.lock`, written with Poetry 2.4.3.
  Runtime: `boto3` and `botocore` 1.44.11, `certifi` 2026.11.20
  (GHSA-6q48-6c7w-9gw2), `cryptography` 50.0.2, `pydantic` 2.14.4, `PyJWT`
  2.15.1 and `urllib3` 2.8.0 (GHSA-8988-9cw3-xx77, GHSA-vxq7-64xx-v4gw,
  GHSA-gh4c-6fx4-qh6g). Development: `black` 26.10.1, `cfn-lint` 1.60.1, `mypy`
  2.4.1, `nuitka` 4.3.5, `pytest` 9.2.0, `ruff` 0.17.6 (the constraint now
  allows `<0.18`), `setuptools` 84.2.1, `tenacity` 9.2.1, `types-requests`
  2.33.0.20261030, with the packages they require. `pre-commit` leaves the
  Poetry dev group, and with it `virtualenv`, `filelock` and their requirements:
  install it as a tool (`pipx install pre-commit` or `uv tool install
  pre-commit`). The pinned installs in `codebuild-windows.yaml`, the
  `ruff` and `cfn-lint` pins in the workflows and the pre-commit `ruff`
  revision follow the lock; the Windows build's `certifi` pin now follows it
  too. Supported Python versions are unchanged (3.10 to 3.13).
- `PyYAML` 6.0.4 in `source/poetry.lock`, with the pinned installs in
  `codebuild-windows.yaml` and `sync-claude-apps-gateway.yml` at the same
  version. It requires Python 3.10 or later, within the supported range.
- The README client table lists the ChatGPT Work desktop app next to Claude
  Desktop under SuperApps; Codex CLI and the IDE extension stay under CLI coding
  harnesses.
- The pull request template uses the wording and headings that the testing-
  evidence check reads, so a body filled in from it passes, and it says which
  pull requests the check skips. The check itself is unchanged.
- `HARNESSES.md`, `ARCHITECTURE.md` and ADR-0037 now say that IAM Identity
  Center users get the OpenAI statements and the Mantle deny once the permission
  set references the auth stack's Bedrock access policy.
- **`gip deploy` refuses server-side metering in `max` mode when it cannot
  attribute usage to a user.** The metering processor names a user only for IAM
  Identity Center sessions and for Direct STS sessions bound to the `email`
  claim. Binding `none` lets the client choose its session name, binding `sub`
  yields a name the quota API never reads (usage lands under
  `UNATTRIBUTED#<role>`), and Cognito identity pool sessions carry no user. With
  `metering_enabled` and `metering_mode: max`, `gip deploy` (a full deploy, or
  the `auth`, `quota` or `metering` stack, `--dry-run` and `--show-commands`
  included) now stops before any CloudFormation call for those profiles and exits 1; in `shadow` mode it
  prints a notice and continues. For an OIDC profile that passes, a run that
  deploys the `quota` or `metering` stack in `max` mode without the `auth` stack
  also reads the deployed auth stack, and stops unless its `SessionNameBinding`
  is `email` and its `FederationType` is `direct`, or when it can't read the
  stack or the stack's status doesn't end in `_COMPLETE`. For a profile on the
  sample's Cognito user pool, `max` mode also
  prints a notice that a user can move to another email address they own,
  which starts a usage row at zero, so every limit starts again
  (`QUOTA_MONITORING.md`, Identity Caveats).
  Upgrade: a Direct STS profile that runs `max` with binding `none`
  sets `session_name_binding: email` in the profile, runs `gip package` and
  distributes the new clients, then runs `gip deploy` (`COST_ATTRIBUTION.md`,
  "Binding session names to the token claim", migration step 3), or switches
  `metering_mode` to `shadow`. Leaving `sub` has no update-safe order, because
  the trust policy accepts one claim at a time. The metering docs now say
  `SessionNameBinding=email` where they said `email|sub`; `sub` stays correct for
  CUR attribution and the per-user deny.
- **Every group policy of a user is enforced.** When a user belongs to
  several groups with policies, `quota_check` applied only the one with the
  lowest limit, so a blocking limit in any other group did not apply; a user
  in a `block` group and in an alert-only group with a lower limit was never
  blocked. It now evaluates each enabled group policy on its own and denies
  when any one of them would deny. When none denies, the response names the
  lowest-limit group policy, as before. `gip quota show` names the same policy
  and lists every group policy it checks; it and `quota_monitor` now order
  mixed token and cost policies as `quota_check` does. Threshold alerts from
  `quota_monitor` never follow group policies, because usage records carry no
  groups: with fine-grained quotas they use the user policy, else the default
  policy, so a user whose only policies are group policies gets no threshold
  alert; without fine-grained quotas they use the deployment's limits.
  Upgrade: redeploy the quota stack
  (`gip deploy quota`). A user in several groups is now blocked by any
  blocking limit among them.
- **Server-side metering attributes usage only to sessions of roles the
  deployment names.** The metering processor used to map any assumed-role
  session whose name contains `@` to that address, whatever the role, so any
  Bedrock-capable role whose caller picks its session name could charge usage to
  another user. `quota-metering.yaml` has a new `AttributedRoles` parameter
  (comma-separated role names; an entry may end in `*` to match a name prefix)
  and passes it to the processor as `ATTRIBUTED_ROLES`; sessions of any other
  role are metered under `UNATTRIBUTED#<role>`. The processor names a user only
  when `identity.arn` is, in full, an STS assumed-role session ARN; anything
  else, such as an IAM user ARN whose path contains assumed-role text, is
  metered under `UNATTRIBUTED#unknown`. `gip deploy metering` builds the
  list from the auth stack's federated role for OIDC, or `AWSReservedSSO_*`
  (every IAM Identity Center role) for IAM Identity Center, plus the new profile
  field `metering_attributed_roles`. For OIDC it stops, whatever the profile
  lists, when it can't read the auth stack's federated role output or, for
  Direct STS, the profile's saved `federated_role_arn` names a different role,
  and it stops if
  it can't name any role. The IAM Identity Center rule is now the name prefix
  `AWSReservedSSO_`, where it was any role name containing `AWSReservedSSO`.
  Upgrade: run
  `gip deploy metering` after `gip deploy auth`. Claude Apps Gateway usage
  through `assume_role` reaches a user's row only when the gateway's role is
  listed in `metering_attributed_roles` in the profile JSON. `AttributedRoles`
  has no default, so the first hand-run update of an existing metering stack
  after the upgrade must pass it, or CloudFormation rejects the update before
  changing anything; later, `aws cloudformation deploy` keeps the previous
  value when it is omitted.
- **The quota API's IAM route names a user only for IAM Identity Center
  sessions.** On deployments without an OIDC issuer, `quota_check` took the
  last segment of any SigV4 caller's ARN as the user when it contained `@`, or
  when the ARN contained `AWSReservedSSO` anywhere. A principal allowed to call
  the API that picks its own session name could therefore read another user's
  quota record and allow or deny decision. It now reads only
  `requestContext.authorizer.iam.userArn` and names a user only when that ARN
  is, in full, an STS assumed-role session ARN of a role whose name starts with
  `AWSReservedSSO_`, by its session name; any other caller gets
  `missing_identity` and is denied. The
  response's `unblock_status` no longer carries `unblocked_by` or `reason`
  (`gip quota unblock` still records both). Upgrade: redeploy the quota stack
  (`gip deploy quota`). A check signed with credentials other than an IAM
  Identity Center permission set's, for example through `QuotaApiInvokePolicy`
  attached to another role, is now denied.
- **IAM: `bedrock-auth-idc.yaml` no longer creates `BedrockIDCRole`.** IAM
  Identity Center users call Bedrock with their permission set's credentials,
  and nothing in this sample assumed the role. The stack now creates only its
  Bedrock access policy, which also carries the CloudWatch statements the role
  used to hold inline, and `gip deploy auth` prints the one-time step that
  attaches the policy to the permission set as a customer managed policy
  reference, so the model allow-list and the Mantle deny reach IAM Identity
  Center users. The `FederatedRoleName` and `AllowedPermissionSetName`
  parameters and the `RoleArn` and `RoleName` outputs are gone; a new
  `PolicyName` output names the policy. Upgrade: the next `gip deploy auth`
  deletes the role (it needs `iam:DeleteRole`, `iam:DetachRolePolicy` and
  `iam:DeleteRolePolicy`). An update fails and rolls back if another stack
  imports the `<stack>-RoleArn` or `<stack>-RoleName` export, and anything that
  assumed the role by hand loses access. After the update, attach the policy
  (`assets/docs/providers/iam-identity-center-setup.md`, step 6) and remove any
  broader Bedrock allow from the permission set.
- **Cognito user pool: the optional external identity provider takes your own
  OIDC issuer.** `cognito-user-pool-setup.yaml` replaces the three earlier
  parameters of its external identity-provider option with
  `ExternalOidcIssuerUrl`, `ExternalOidcClientId`, `ExternalOidcClientSecret`
  (`NoEcho`) and `ExternalOidcProviderName` (default `ExternalOIDC`). The
  client ID is no longer masked with `NoEcho`, since it is not a secret; the
  secret still is. The option stays off by default: it is on when
  `ExternalOidcIssuerUrl` is set, and a rule then requires the client ID and
  secret. The provider asks for the `openid email profile` scopes and maps the
  standard claims (`sub` to `preferred_username`, and `email`, `given_name`,
  `family_name`). The outputs that describe the option are now
  `ExternalOidcSetupInstructions` and `ExternalOidcManualSetup`, and the user
  pool tag is `ExternalOidcIntegration`. The guide, runbook section 6a and
  `RESOURCE_INVENTORY.md` follow.
  **Upgrade note.** A stack that never set the option changes only that tag
  and the output name on update; no resource is replaced. A stack that set it
  must pass the new parameters on its next update, or the update deletes the
  identity provider and its custom resource, function and role. To keep the
  existing provider, set `ExternalOidcProviderName` to its current name (`aws
  cognito-idp list-identity-providers --user-pool-id <id>`), because a new
  name replaces the provider, and set `ExternalOidcIssuerUrl` to its issuer
  (`aws cognito-idp describe-identity-provider`). Before updating, check that
  the provider allows the `email` and `profile` scopes, which the user pool
  now requests in addition to `openid`, and releases the standard `email`,
  `given_name` and `family_name` claims: the earlier mapping read other claim
  names.
- **The collector builder is verified before it runs.** `gip package` and
  `scripts/prepare-offline-go-bundle.sh` (run by `gip package
  --prepare-offline`) check the OpenTelemetry Collector Builder (OCB) binary
  against the SHA-256 that its release publishes, pinned per OS and architecture
  next to `OCB_VERSION` in `package.py`; the script reads the same table.
  `gip package` checks on download and on every reuse of the cached copy in
  `~/.cache/ocb`; a mismatch or an asset without a pinned digest stops the
  collector build before the builder runs, and packaging continues without the
  sidecar collector and prints why. The script checks before it makes the
  builder executable or runs it, in both `prepare` and `install`, and on a
  mismatch removes the file and exits non-zero; with no pinned digest it does
  not download. Both write a download to a temporary name and give it the
  builder's name only after it verifies. A cached builder that no longer
  matches must be checked and removed by hand. The script now needs
  `sha256sum` or `shasum`.
- **Package builds pin the packages they install by name.** The Linux Docker
  builds of the Python credential provider and OTEL helper, the macOS
  cross-architecture build environment and the CodeBuild buildspecs in
  `codebuild-windows.yaml` (Windows, Linux x64 and Linux arm64) install each
  package named in a `pip install` at an exact version; the Docker and
  CodeBuild builds also pin the pip they upgrade to (26.3). The packages those
  depend on are not pinned and resolve within the ranges the named packages
  declare. Packages the CLI also depends on take their `source/poetry.lock`
  version: the Docker and macOS builds read it from the lock and fail rather
  than install a named package without a pin, and a test fails when a
  buildspec version differs from the lock. The exceptions keep earlier build
  pins (PyInstaller 6.3.0 in the Docker and Linux CodeBuild builds, six 1.16.0
  in the credential provider's Docker build, Nuitka 2.7.12 on Windows) or hold
  certifi at 2026.10.23 on Windows, a release without the CA-bundle advisory
  that affects the lock's version. The Windows build installs Python 3.12.10
  from Chocolatey (`python312 --version 3.12.10`); its MinGW compiler is not
  pinned and takes the feed's latest version. Redeploy the CodeBuild stack to
  use the new buildspecs; a macOS build environment created before this change
  keeps its packages until it is rebuilt.
- **Workflows pin their actions and their pip installs.** Every third-party
  action reference names a full commit. References that named a tag now name
  the commit that tag pointed to on 2026-11-12, with the tag kept as a
  trailing comment so Dependabot can still propose updates. Every package a
  workflow names in a `pip install` carries an exact version; packages also in
  `source/poetry.lock` use the lock version, and `detect-secrets` is 1.5.0,
  the version that writes `.secrets.baseline`. The packages those depend on
  resolve within their declared ranges. A test fails when a workflow uses an
  action by tag or branch, or installs a named package without an exact
  version.
- **The example security plugin logs outside the project tree.**
  `command_security_check.sh` and `security_check.py` append to
  `~/.claude/security-audit.log` instead of `.claude/security-audit.log` in the
  project, because a flagged command can carry a token and a file in the project
  can be committed. The log is created readable by the user only, and
  `CLAUDE_SECURITY_AUDIT_LOG` sets another path. If the log can't be written,
  both hooks warn on stderr and enforce as usual: the command hook still exits 2
  for a blocked command, also when `HOME` is unset or stderr is closed. A
  project that used the plugin before may still hold the old log under its
  `.claude/` directory; delete it.
- **Cognito user pool: a changed email address must be verified first.**
  `cognito-user-pool-setup.yaml` sets `UserAttributeUpdateSettings` so that a
  changed `email` takes effect only after the user confirms the code sent to
  the new address; until then the original address stays active and in the
  tokens. The guide explains how an administrator changes an address.
  **Upgrade note.** A stack update changes the user pool in place; nothing is
  replaced. From then on, a user who changes their own `email` keeps the old
  address until they enter the code sent to the new one. Addresses changed
  before the update keep their current value: review users whose
  `email_verified` is `false`. Users who sign in through the external provider
  show `false` unless an administrator sets it, because the provider's
  `email_verified` claim is not mapped and Cognito treats a mapped address as
  unverified by default; their address comes from the provider. An
  administrator changes an address with `aws cognito-idp
  admin-update-user-attributes`, adding `Name=email_verified,Value=true` to
  make it active without a code.
- The Claude Apps Gateway pin in `vendor/aws-samples/anthropic-on-aws/UPSTREAM.json`
  moves to `aws-samples/anthropic-on-aws` commit `7163e8f` (2026-11-10). The deploy
  steps in `APPS_GATEWAY.md` now say to stage the Linux `claude` binary before
  `deploy.sh`, which the upstream script checks for at this commit.
- The Codex harness config no longer selects the `amazon-bedrock` (Mantle)
  provider, which governed credentials deny (for IAM Identity Center, when the
  permission set carries the deny).
- **IAM: the Direct STS role's `MaxSessionDuration` follows the profile** in the
  six OIDC auth templates (`bedrock-auth-okta`, `-azure`, `-auth0`, `-google`,
  `-generic` and `-cognito-pool.yaml`). The new `MaxSessionDuration` parameter
  (3600–43200 seconds; default 43200, the previous fixed value) sets the role's
  maximum, and the Direct `ConfigurationJson` output requests the same duration.
  For Direct STS, `gip deploy auth` passes the profile's `max_session_duration`
  (43200 when it is null or 0). It stops before CloudFormation runs when the
  value is outside 3600–43200, and it warns when it lowers an existing role. STS
  rejects a longer request, so a lower value now caps modified clients too.
  Lowering the value stops clients packaged with a longer duration until they
  install a new package, so update the profile, run `gip package` and distribute
  the package, then run `gip deploy auth`. A Direct profile whose JSON has no
  `max_session_duration` loads 28800, and its next `gip deploy auth` lowers the
  role from 43200 to 28800, which matches what its packaged clients request.
  Cognito federation and IAM Identity Center are unchanged. Changing an existing
  role needs `iam:UpdateRole`.
- **IAM: the federated role gains two statements in all eight auth templates**
  (`bedrock-auth-okta`, `-azure`, `-auth0`, `-google`, `-generic`,
  `-cognito-pool` and `-idc.yaml`, and `cognito-identity-pool.yaml`).
  `AllowCloudWatchOtlpMetrics`, present only in sidecar mode (new
  `MonitoringMode` parameter, default `central`; `gip deploy` sets it from the
  profile, and console or hand-deployed sidecar stacks must set
  `MonitoringMode=sidecar` or the collector's exports fail with HTTP 403), allows
  `cloudwatch:PutMetricData` without a namespace, only on the account's OTLP
  dataset (`arn:<partition>:cloudwatch:*:<account>:dataset/default`), which the
  sidecar collector's OTLP export needs. `AllowBedrockShortTermBearerToken`
  allows `bedrock:CallWithBearerToken` on `*`, only for `SHORT_TERM` tokens and
  only in `AllowedBedrockRegions`, which Claude Desktop's short-term Amazon
  Bedrock API key needs. Classic metric publishing stays scoped to the usage
  namespaces. Redeploy the auth stack to apply them. In sidecar mode the OTLP
  grant lets any federated user write metrics under any identity; see Current
  Limitations in `QUOTA_MONITORING.md`. IAM Identity
  Center credentials come from the permission set, not `BedrockIDCRole`, so add
  the bearer-token statement, and for sidecar monitoring the OTLP statement, to
  the permission set
  (`assets/docs/providers/iam-identity-center-setup.md`).
- Claude Apps Gateway and Claude Desktop bootstrap now use a verified fetch of
  the exact `aws-samples/anthropic-on-aws` commit pinned in `UPSTREAM.json`.
  The upstream subtrees are not committed; the fetch reconstructs and checks
  their Git tree identities (paths, types, executable modes, symlink targets,
  and bytes). An on-demand workflow, which a maintainer starts, tests pin updates and opens
  a review PR without auto-merging or deploying. Legacy profile fields and destroy commands remain
  only for migration and cleanup of previously deployed GIP stacks.
- Live validation on 2026-08-14 confirmed all 14 stacks deploy/update in a
  fresh Cognito OIDC sandbox in `us-east-1`; `gip test` passed all six checks,
  and Ubuntu 24.04, Windows Server 2022 standard-user, and macOS Sequoia arm64
  clients installed from presigned ZIPs, authenticated, and completed Claude
  Code inference. The Windows installer also passed the full native transaction
  matrix (admin refusal, rollback, reinstall, tamper and foreign-state refusal).
  Headless macOS Keychain re-read remains unverified because native consent UI
  is required.
- A second clean end-to-end run on 2026-08-15 redeployed all 14 stacks from
  committed source with no hand patches, passed `gip test` 6/6 before and after
  the full LV matrix, and repeated Linux, Windows, and macOS client coverage.
  macOS `gip cleanup` removed every manifest-owned file and AWS profile. The
  answers-file path now enables metering directly (F-031), removing the last
  manual profile edit from a non-interactive deployment.
- The supported Python range is now 3.10 through 3.13, and Linux distribution
  instructions explicitly require `unzip`.
- Guardrail defaults retain harmful-content filtering without
  `PROMPT_ATTACK`, use `Messages: COMPREHENSIVE` and `System: SELECTIVE` for
  Claude Code compatibility, roll immutable versions through
  `PolicyRevision`, and include apply-guardrail permissions.
- Memory is explicitly log-only, and web-search group entitlement is explicitly
  unavailable until their AgentCore identity representations are redesigned.
- Generated Aider and Pi configs use the selected model; live validation used
  Aider 0.86.2 and Pi 0.73.1 with Sonnet 4.5 because Sonnet 5 payloads were
  incompatible. OpenCode 1.18.18 inference and web-search MCP connected;
  Codex 0.147.0 received the expected governed Mantle deny.

- **Agent Registry GA cutover (ADR-0029 day-one execution, 2026-08-12).**
  The skills registry now defaults to the GA `agent-registry` API surface
  (`ga-2026-08-06`); `GIP_AGENT_REGISTRY_API_SURFACE=preview-2026-07-08`
  is the explicit fallback until the preview endpoints shut down
  2026-09-17. `update_skill_definition` is implemented on the GA surface
  (shape verified against the botocore `agent-registry-control/2025-12-01`
  service model, unblocking `gip skills approve` on GA), and the GA
  `UpdateRegistry` description wrapper is handled. `skills-registry.yaml`
  gains an `AgentRegistryApiSurface` parameter wired into both Lambda
  environments, dual-namespace IAM grants, and a dual-source
  pending-approval EventBridge rule (drop the `bedrock-agentcore` grants
  after 2026-09-17). Requires boto3/botocore >= 1.43.69 for the GA surface;
  CLI and quick-create packaging bundle boto3/botocore 1.43.70 into the
  skills Lambdas instead of relying on the runtime SDK.

### Added

- **Answers-file key `quota.enable_finegrained_quotas`.** `gip init --from-file`
  had no key for fine-grained quota policies, so an unattended deployment
  needed a hand edit of the saved profile. The new boolean key, named like the
  profile field `enable_finegrained_quotas` and like its neighbour
  `quota.enable_bypass_detection`, sets that field; `--export-answers` writes
  it. A value that is not a boolean is an error (an empty value or `null`
  counts as leaving the key out; as for every boolean key, YAML also reads
  the unquoted words `yes`, `no`, `on` and `off` as booleans), and so is
  `true` with `quota.enabled: false`, as for
  `metering.enabled`. An answers file without the key gives the same profile
  as before: `false` for a new profile, and with `--force` the value already
  in the profile, so a hand edit still works. A file that carries the key
  sets the field either way: `false` over a hand-set `true` turns the
  policies off at the next `gip deploy quota`. The interactive wizard asks
  nothing new. See `QUOTA_MONITORING.md` (Fine-Grained Quota Policies) and
  the answers-file example in `CLI_REFERENCE.md`. Unit-tested; not
  live-tested. Upgrade note: answers files without the key behave as before.
  `--export-answers` now writes the key, which earlier versions of `gip`
  reject as an unknown key. A profile that has the field `true` while quota
  is off exports a file that `gip init --from-file` refuses until one of the
  two is changed.

- **`gip validate` checks the access controls in one run.** It runs the checks
  of the "Validate the controls step by step" section (see `gip validate` in
  `assets/docs/CLI_REFERENCE.md`) with the profile's latest package, and
  prints `PASS` only for a control it saw hold in this run. Identity: the
  session is on the profile's role and account, its name is the claim the
  trust policy binds (`email` or `sub`), and STS refuses the same ID token
  with another session name; with `SessionNameBinding=none` the line is
  `SKIP` once the session is on the profile's role and account, because
  nothing enforces the name. Allowed model: the profile's
  `selected_model` answers; the line names it, and the models the generated
  client settings pin per tier are not called. Denied model and denied Region:
  `amazon.nova-pro-v1:0`, and a
  Region outside `allowed_bedrock_regions` that every account has enabled by
  default, are denied with `AccessDeniedException`; the Denied model line names
  the same policy (`RestrictToAnthropicModels`, and `AllowOpenAIModels=true`
  when the profile allows OpenAI models) whether or not credentials were
  issued. When AWS's denial message names a service control policy, the
  Denied model or Denied Region line names that instead. With Cognito
  Identity Pool federation, where the profile records no
  identity pool to compare, the three model lines also name the role and
  account the credentials are for, from `sts:GetCallerIdentity`, and say that
  role is not compared with the profile (not live-tested). Quota block:
  `PASS` only
  when the quota API says the user is over a blocking limit and
  credential-process issues no credentials; an allowed answer is `SKIP` with
  the API's reason and how to see a block. Each model call is a Converse
  request with `maxTokens` 1. `--quota` also asks the quota API's `/check`,
  and `--clear-cache` clears the profile's cached credentials first. Each
  control prints one `PASS`, `FAIL`, `SKIP` (with the reason) or `ERROR`
  (could not be decided, for example on throttling) line with where it is
  enforced and a document link, and `--json` gives the same as JSON. Exit
  codes: `0` when nothing failed or was undecided, `1` on a failure, `2` when
  a control could not be decided or none was checked. If the package's
  federation type, federated role or session-name binding differs from the
  profile's, every control line is `ERROR` and nothing is called.
  IAM
  Identity Center and no-sign-in profiles get `SKIP` for every control, each
  line naming what decides it on that path: the permission set, or the
  policies of your own credentials, for the four access lines, and for the
  Quota block and Credential cache lines their own enforcement point
  (credential-process's quota check and the Identity Center token cache; with
  no sign-in, nothing). A
  profile with the Claude apps gateway gets an extra `SKIP` line for it. The
  command changes no policy, stack or profile setting; like any sign-in it
  refreshes the local credential cache (with `credential_storage: session`,
  the signed-in user's session credentials in `~/.aws/credentials` on the
  machine that runs it, until they expire), the allowed-model call is billed
  (one
  output token), and the denied-model and denied-Region probes each leave an
  access-denied event in CloudTrail (LV-20 records what the event history
  held after the re-run). `gip test` is unchanged. The command is built and
  unit-tested,
  and was run live in one configuration (LIVE_VALIDATION LV-20: generic OIDC
  with a Cognito user pool, Direct STS, `SessionNameBinding=email`,
  fine-grained quota in cost mode with metering `max`, eu-central-1); every run
  prints a line that says so and points to LV-20, and `--json` carries it as
  `note`. Not live-tested: `SessionNameBinding=none` and `sub`, Cognito
  Identity Pool federation, IAM Identity Center and no-sign-in profiles, the
  Claude apps gateway line, exit code 2,
  and the `ERROR` lines for a package that differs from the profile.
  Upgrade note: none; nothing existing changes.

- A companion page for readers of the AWS post "Build a governed generative AI
  inference solution on Amazon Bedrock":
  [assets/docs/BLOG_COMPANION.md](assets/docs/BLOG_COMPANION.md), linked near the
  top of `README.md` and `QUICK_START.md` and from the documentation site's
  navigation. For eleven points it says what the post shows, what the sample
  does and what to do: budgets in dollars or tokens; Claude Desktop usage, which
  the quota check gates but does not count per user; Region scoping and global
  cross-Region inference profiles, with a service control policy that denies
  `global.*` profiles (taken from the AWS documentation, not live-tested);
  guardrail scope with the default empty include list; pricing for models
  without a rate; which identity providers were live-tested; the ChatGPT Work
  and Codex test scope; Claude apps gateway or credential-process; the
  deployment paths the post does not show; what else the repository contains;
  and the post's validation steps with the commands and expected results.
- ChatGPT Work and Codex (desktop app, CLI, IDE extension) as governed
  consumers through the `amazon-bedrock-runtime` provider (ADR-0037). New
  auth-stack parameter `AllowOpenAIModels` (default `false`; profile and
  answers-file field `allow_openai_models`) grants `bedrock:InvokeModel` on
  OpenAI inference profiles, foundation models and the account's default
  project. `DenyBedrockMantleEndpoint` is unchanged. `gip package --harnesses
  codex` now writes a Bedrock Runtime config plus `codex.env` for the desktop
  app. Budgets for these users need server-side metering in `max` mode. IAM
  Identity Center users get their permissions from the permission set, so a
  narrower permission set needs the two OpenAI statements, and every
  permission set should carry `DenyBedrockMantleEndpoint` to keep Mantle denied
  (`assets/docs/providers/iam-identity-center-setup.md`; not live-tested with
  Identity Center).
  Live-verified with Codex CLI 0.160.0 in `eu-central-1` on 2026-10-02
  (LIVE_VALIDATION LV-18); the ChatGPT desktop app was not tested.
- Optional admin `harnesses/codex/requirements.toml` for ChatGPT Work and
  Codex: enforces `model_provider = "amazon-bedrock-runtime"`,
  `allowed_login_methods = ["api"]`, `allowed_web_search_modes = []` and
  `[features] in_app_updates = false`. Not installed automatically; the
  enforcement was not live-tested.
- Optional `oidc_scopes` for `provider_type: generic` (profile, answers file,
  `config.json`, Go and Python credential providers). OneLogin rejects the
  default `offline_access` scope on the authorization-code flow. Absent keeps
  today's scopes. OneLogin notes added to the generic OIDC guide.
- OpenAI pricing families in `shared/pricing.py` (GPT-6 Sol/Luna/Astra,
  GPT-6.1 Sol, GPT-5.6 Sol/Terra/Luna; Global and US Geo; long context above
  272K input tokens) from the Amazon Bedrock model cards.
- **`gip deploy metering` can adopt an existing invocation-logging
  configuration.** The new profile field `metering_adopt_existing_config`
  (answers file `metering.adopt_existing_config`, default false) passes
  `AdoptExistingConfig=true` to every metered Region's stack; `gip init` asks
  about it when metering and quota monitoring are enabled. Adoption accepts only
  a metadata-only configuration that delivers to CloudWatch Logs, and leaves
  that configuration unchanged. Deleting the stack leaves an adopted
  configuration in place. Profiles without the field deploy the same parameters
  as before. QUOTA_MONITORING documents the create, update and delete behavior.
- **Opt-in Standard safeguard tier for enforced guardrails.**
  `guardrails.safeguard_tier: STANDARD` (profile `guardrails_safeguard_tier`,
  which `gip init` asks about when guardrails are enabled) deploys the content
  filters on the Amazon Bedrock Guardrails Standard tier, which is more robust
  and supports more languages and code-related prompts. Standard tier uses
  cross-Region guardrail inference, so `gip deploy guardrails` decides the tier
  for each guardrails Region. A Region uses Standard with its guardrail profile
  (for example `us.guardrail.v1:0`, `eu.guardrail.v1:0`, `uk.guardrail.v1:0`)
  when it has one and, for a data-residency profile (`au`, `eu`, `jp`,
  `us-gov`), when that guardrail profile evaluates only inside the geography.
  Every other Region deploys Classic, exactly as a Classic profile does; for
  example, ca-west-1 in a US profile's default Regions and ap-southeast-4 in an
  `au` profile's. `gip deploy guardrails` and `--show-commands` print each
  Region's tier, guardrail profile and destination Regions, with the reason for
  each Classic fallback, and stop when `allowed_bedrock_regions` is empty or
  when no guardrails Region can use Standard (as with `jp` and its default
  Regions, where Tokyo's only guardrail profile is `apac.guardrail.v1:0`); `gip
  init --from-file` rejects the same answers. `gip deploy guardrails` also warns
  about destination Regions outside `allowed_bedrock_regions`, and stops when
  the deployed auth stack lacks the new grant. The governed roles now allow
  `bedrock:ApplyGuardrail` on the account's guardrail profiles, so redeploy the
  auth stack (`gip deploy auth`) before a Standard-tier guardrail; other roles
  that invoke in-scope models need the same grant. Classic stays the default,
  and Classic stacks deploy unchanged.
- **Opt-in model restriction for managed settings.** The new
  `restrict_model_selection` setting (default false), which `gip init` asks
  about after a yes to the managed default model, restricts Claude Code to the
  model selected in `gip init`. With managed settings and `lock_default_model:
  true`, `gip package` then pins the default model's tier to that exact model
  (an Application Inference Profile for that tier still takes precedence) and
  writes `availableModels`, listing the pinned Bedrock IDs for the default (Opus
  and Sonnet for `opusplan`) plus the Haiku-tier model, which background tasks
  use and users can also select, and `enforceAvailableModels: true`. Claude
  Code's `/model` then rejects another model, and `--model` or `ANTHROPIC_MODEL`
  naming one is replaced at startup with a warning, so the session starts on the
  default (observed for `--model` in Claude Code 2.1.318). Claude Code's default
  prefix matching also admits later model IDs that extend a pinned ID. A Fable
  default is pinned with `ANTHROPIC_DEFAULT_FABLE_MODEL`. Requires Claude Code
  v2.1.175 or later. The restriction binds Claude Code only and a local
  administrator can edit the file, so IAM remains the boundary for models and
  Regions. On its own, `lock_default_model` still sets a default, not a lock,
  and the new setting does nothing in user scope or without
  `lock_default_model`.
- Claude apps gateway deployment on ECS Fargate (`d6cae33`), with full
  `gip deploy/destroy/status gateway` CLI wiring and automatic
  `forceLoginMethod`/`forceLoginGatewayUrl` managed-settings injection
  (`a2aa6e7`).
- Server-side tamper-proof usage metering, Phase 1: per-region
  `quota-metering.yaml` stack sources per-user usage from Bedrock model
  invocation logs (metadata only), reconciles against client telemetry with a
  drift metric + SNS alert, and offers `METERING_MODE=max` enforcement
  (`f555a1b`; design in `assets/docs/designs/server-side-metering-design.md`).
- Prompt-cache savings visibility: `calculate_cache_savings()` helper,
  dashboard widgets (org cache hit rate, estimated $ saved, per-user cache
  read/write), and exact per-family Athena queries `CacheSavingsByUser` /
  `CacheSavingsByModel` (`c52f60e`).
- Multi-harness support: `gip package --harnesses` generates verified Bedrock
  configs for OpenCode, OpenAI Codex CLI, Pi, and Aider on top of the same
  credential-process SSO/quota/attribution plug; flagship doc
  `assets/docs/HARNESSES.md` (`f70b1b4`).
- Default-on server-side model governance: `RestrictToAnthropicModels` parameter with explicit opt-out for approved exceptions
  across all auth stacks scopes IAM invoke permissions to Anthropic models
  (`81982b2`).
- Non-interactive/GitOps init: `gip init --from-file answers.yaml` with
  `--export-answers` round-trip (`4665024`).
- Cost-mode SNS budget warnings at 80/90/100% of monthly/daily USD budgets
  (`df07bbf`).
- `gip models check` — live model-catalog drift detection against
  `ListFoundationModels`/`ListInferenceProfiles` (`c111a10`).
- Data-residency warnings in the init review step and answers-file mode, plus
  a role-based presigning option (`PresignPrincipalType=role`) for the
  distribution stack that eliminates the static IAM user access key
  (`272ea6b`).
- Architecture Decision Records (`assets/docs/adr/`) documenting decisions,
  alternatives considered, and evidence (`25767fc`), extended by the hardening
  pass to cover every accepted, rejected, and deferred decision.
- Operational runbooks (`assets/docs/RUNBOOKS.md`): IdP client-secret/certificate
  rotation, OTEL collector outage, quota subsystem failure, version upgrades,
  and Cowork service-token rotation.
- `assets/docs/HARDENING_REVIEW.md` — enterprise hardening findings and follow-ups (`8c9f8c2`).
- Per-user gateway entitlements: opt-in Cedar policy engine on the AgentCore
  gateway authorizer — a valid id_token alone no longer grants tool access
  (`HARDENING_REVIEW.md` finding #5; `d7161f9`; ADR-0014).
- Opt-in `sts:RoleSessionName` trust-policy binding (`SessionNameBinding=email|sub`)
  so CUR/CloudTrail attribution is IdP-signed, not client-asserted
  (`4e36b2f`, `dcd720c`; ADR-0015).
- Structural parity test suite for the six OIDC auth templates, plus the
  google-template drift fix it caught (`8f66976`, `cf47fb4`).
- Opt-in account-level Bedrock Guardrails enforcement stack
  (`guardrails-enforcement.yaml`; `055bedb`; ADR-0020).
- Opt-in AgentCore Memory stack behind the websearch gateway: extracted-only
  default, customer-managed KMS, retention sweeper, per-user erasure
  (`gip memory forget-user`), data-classification doc `MEMORY.md`
  (`9fc74f8`, `55066b4`; ADR-0016).
- Governed skills registry: `skills-registry.yaml` (S3 artifacts + Agent
  Registry) with `gip skills publish/list/approve/sync` and
  `assets/docs/SKILLS_REGISTRY.md` (`f1de421`, `164629c`; ADR-0017), plus a
  deterministic skill eval runner `gip skills eval` driven by `eval.yaml`
  with drift-vs-baseline scoring (ADR-0023).
- Model lifecycle automation: lifecycle dates and EOL warnings in
  `gip models check`, `--propose` codegen, additive `extra_models` overlay,
  and a daily `model-lifecycle.yaml` alert ladder (`f972ae5`, `17bd382`;
  ADR-0018).
- Gateway MCP tools in every capable harness: Claude Code via native
  `headersHelper` config, OpenCode/Codex via a new
  `credential-process --mcp-proxy` stdio shim with per-request token refresh
  (`1201660`, `a700d6b`; ADR-0024).
- Mantle endpoint governance: explicit `DenyBedrockMantleEndpoint` on
  governed credentials until metering parity exists (`d818b2b`), plus a
  fail-visible `MantleEndpointUsageAlarm` tripwire in each metering stack
  (ADR-0022).
- Optional Application Inference Profile attribution: per-tier AIP ARNs from
  `gip init` override Claude Code model defaults at packaging for
  team/cost-center cost allocation (ADR-0021).
- Enterprise deployment guides: `MULTI_ACCOUNT.md`, `NETWORK_ISOLATION.md`,
  `SIEM_EXPORT.md`, the IdP requirements contract (`8d554b1`, `7676fca`,
  `436e65e`, `34ff970`; ADR-0019), and a per-component failure matrix
  `FAILURE_POSTURE.md`.

### Deprecated

- Python credential provider (`source/credential_provider/`): formally marked
  deprecated in favor of the Go credential-process (default since June 2026).
  Still shipped via `gip package --legacy` and as the automatic fallback when
  Go >= 1.24 is unavailable; also anchors the Go/Python parity tests. No
  functional change. Removal conditions and timeline:
  `assets/docs/adr/0013-legacy-python-credential-provider.md`.

### Fixed

The first nine entries were found in an end-to-end sidecar-mode test on
2026-10-26 and 2026-10-27.

- **Sidecar collector never started on macOS and Linux.** Packages install the
  Go `otel-helper`, and only the shell, PowerShell and Python helpers started
  `~/gip/otelcol`, so nothing listened on `localhost:4318` and sidecar usage
  never reached CloudWatch. The Go helper now starts the collector under the
  `<profile>-collector` profile, at most once. It skips the start when the
  receiver port already answers (for example the CoWork `otel-helper --proxy`)
  and keeps debug switches and tokens out of the collector's environment.
  Windows followed later; see the Windows entry below.
- **Sidecar OTLP export was denied (HTTP 403).** The namespace-scoped
  `PutMetricData` statement could not authorize OTLP ingest, which carries no
  namespace, so quota usage stayed at 0. Fixed by `AllowCloudWatchOtlpMetrics`
  (see Changed).
- **Claude Desktop bearer tokens failed to authenticate.** `credential-process
  --desktop` presigned the token with `UNSIGNED-PAYLOAD`; it now signs the
  empty-body hash, as botocore does, pinned by a known-answer test.
- **Claude Desktop bearer tokens were not authorized** (`not authorized to
  perform: bedrock:CallWithBearerToken on resource: *`): the action has no
  resource type, so the model-ARN statements never matched. Fixed by
  `AllowBedrockShortTermBearerToken` (see Changed).
- **`credential-process --clear-cache` did not force a new sign-in.** It left
  the cached id_token, which the next run used to re-federate silently for up
  to an hour, and left the refresh token when the macOS Keychain refused the
  delete (an item created by another build). It now deletes both, or
  overwrites a refused item with an empty token, and exits 1, saying so, when a
  token could not be cleared.
- **`gip test` left `[profile gip-test-*]` sections in the AWS config.** The
  config is now restored when the test ends, on success, failure or Ctrl-C,
  byte for byte unless something else changed it meanwhile. A symlinked
  `~/.aws/config` stays a symlink.
- **Windows Claude Desktop policy instructions were wrong for standard users.**
  Importing `cowork-3p.reg`, or removing its values, needs an elevated session
  of the user's own account. The generated `Set-CoworkPolicy.ps1` does not work
  for standard users, and the ADMX alternative uses the legacy AWS profile mode,
  needs Keyring credential storage and has not been validated end to end.
- **`gip test` passed while the role could not export OTLP metrics.** A new
  sidecar-only "OTLP Metrics Export" check sends an empty, signed OTLP export
  and fails on HTTP 403; under the old policy CloudWatch returned 403 for it
  (`assets/docs/LIVE_VALIDATION.md`). The "Local Collector" check now inspects
  the binary with `otelcol components` instead of starting a second collector.
- **`gip deploy` in sidecar mode printed errors for stacks it does not deploy**
  (networking and the central collector) in its summary.
- The landing-page distribution backend verifies the ALB-signed identity header
  before trusting it: the token must use `ES256`, must carry this deployment's
  load balancer ARN in its `signer` field, and must not be expired, and its
  segments are decoded as base64url rather than standard base64. The ALB invoke
  permission is scoped to the stack's own target group instead of every target
  group in the account, which requires a one-time target-group replacement when
  upgrading a landing-page deployment (`assets/docs/RUNBOOKS.md`).
- Quota enforcement for IAM Identity Center users resolves the caller from the
  HTTP API payload format 2.0 IAM context (`requestContext.authorizer.iam`),
  keeping the payload format 1.0 location as a fallback. IDC quota checks
  previously found no identity on the deployed route and failed closed with
  `missing_identity`. The Identity Center setup guide now states when the
  developer bundle includes credential-process and when quota is enforced.
- Stable releases are cut only from `main`. A manual workflow dispatch from any
  other ref no longer tags or publishes a release, binaries are published only
  when the release job succeeds, and both jobs check out and verify the released
  commit so published binaries match the tagged tree.
- Live-validation environment and prerequisite fixes: Python 3.13 is included
  in the supported range (F-001), and Linux installation guidance includes
  `unzip` commands for supported distributions (F-015).
- Guardrail discovery and teardown inspect enabled, configured, or explicitly
  requested regions rather than every partition region (F-002), and destroy
  removes cross-region artifact stacks created by metering (F-030).
- CloudFormation templates larger than the 51,200-byte inline limit are uploaded
  to the deployment artifacts bucket and submitted by `TemplateURL` (F-003).
- Cost-mode quota deployment and default policies retain cost accounting
  (F-004); cost-only `gip quota set-*` commands no longer require a token limit
  (F-013); and fine-grained policy mutations fail clearly when fine-grained
  enforcement is disabled (F-014).
- Metering, log-group, and lifecycle resource tags use only service-supported
  characters (F-005).
- Guardrails no longer configure unsupported prompt-attack output filtering
  (F-006), federated roles can apply enforced guardrails (F-011), Claude Code
  defaults exclude prompt-attack scanning and selectively scan system content
  (F-016), and `PolicyRevision` rolls policy changes into a new immutable
  enforced version (F-019).
- Skills Registry dependency bundling falls back to `uv pip` when the active
  Python environment has no `pip` module (F-007), and registry readiness polling
  accommodates the observed asynchronous creation time (F-009).
- AgentCore Memory remains explicitly log-only and no longer attempts to forward
  the restricted `Authorization` header pending an identity-context redesign
  (F-008).
- Packaged `config.json` uses the canonical nested `profiles` schema while the
  Python credential provider and package tests retain legacy flat-schema
  compatibility (F-010).
- `gip test` resolves credential-process paths before changing its subprocess
  working directory (F-012).
- Windows installation resolves placeholders in staged destination files without
  mutating the source package and fails fast without interactive pauses (F-017),
  uses a non-ambiguous harness staging variable (F-026), and explicitly returns
  success after a completed headless install (F-027).
- The macOS installer displays Keychain consent guidance only when a packaged
  profile selects keyring storage (F-018).
- Installers place resolved harness and MCP configs under `~/gip`, preserving
  nested paths and replacing credential-helper placeholders (F-020), and
  distributed archives include the complete generated `harnesses/` tree
  (F-021).
- Generated Aider and Pi configs use the selected compatible model instead of an
  incompatible Sonnet 5 default (F-022, F-025).
- The web-search gateway role includes policy-engine read and decision actions
  required by AgentCore's creation checks (F-023). Group enforcement remains
  unavailable because AgentCore exposes Cognito group claims to Cedar as strings
  rather than sets, pending delimiter-safe identity redesign (F-024).
- Live-validation procedures use a token fixture that reaches the intended
  internet-facing shared-token rule (F-028), and document the explicit
  `RestrictToAnthropicModels=false` governance decision required to test opaque
  application inference profiles (F-029).

- Collector ingress now rejects plaintext by default. Production and
  internet-facing central monitoring require HTTPS; an explicit internal-only
  local-development compatibility flag is documented for temporary migration.
- Customer-facing regional guidance now routes verified Windows CodeBuild
  workloads in London and Canada Central in-region, warns that opt-in AgentCore
  Memory content is stored in `us-east-1`, and removes the analytics partition
  projection's 2030 hard stop.
- Windows installer transactions now preserve file-backed content under Windows
  PowerShell 5.1 and clean up only empty directories created by a failed run.
- Documentation now keeps enforcement state inside each inference cell, lists
  every production gateway gate, and estimates infrastructure with explicit
  formulas that include the Claude apps gateway.
- quota: cost-based limits now work end-to-end without fine-grained policies
  (`9d38075`).
- quota: DynamoDB failures now propagate so `fail_closed` actually denies —
  previously swallowed and treated as "allow" (`8316324`).
- metering: dedup markers commit atomically with usage accrual via
  `TransactWriteItems`, closing a double-count window on retries (`c694ab8`);
  cache-token capture broadened to every documented spelling family, counted
  once per read/write class.
- IAM hardening from the CFN security review: otel-collector port-80 listener
  now redirects to HTTPS, end-user `PutMetricData` grants namespace-scoped,
  `SecretStoreRole` scoped to its one secret, analytics confused-deputy trust
  conditions, CodeBuild logs policy scoped (`934e591`, `051c75c`, `96f4c23`,
  `8983f8b`, `23ddfe4`).
- init: the all-commercial region sentinel expands into real regions at
  assignment (`90d8e58`); `gip deploy s3bucket` is dispatchable (`7d6124d`);
  GovCloud model-tier resolution respects the us-gov residency guard
  (`3aa9df8`); `okta_auth_server` is packaged under both runtime keys
  (`5138662`).
- bootstrap: device-code grant expiry is enforced in the request path
  (`ce5c419`).
- init wizard: the monthly token-limit prompt default no longer reverts to 225
  on re-run — `_check_existing_deployment` now derives `monthly_limit_millions`
  from the saved raw-token limit.
- init wizard: the sidecar monitoring mode description incorrectly stated that
  Claude Desktop telemetry is not supported; sidecar mode is supported via the
  local otel-helper proxy (`otel-helper --proxy`).
- **The sidecar collector now starts on Windows.** The Go `otel-helper` starts
  `%USERPROFILE%\gip\otelcol.exe` the same way it starts `~/gip/otelcol` on
  macOS and Linux: at most once, without a window, under the
  `<profile>-collector` profile, and only when nothing already answers on the
  receiver port. Sidecar-mode usage from Windows devices is now exported to
  CloudWatch, where the quota monitor's usage query reads it. `install.bat` no
  longer prints the known-limitation warning. Reinstalling stops the running
  collector before replacing it, and `gip cleanup` now identifies and stops the
  collector on Windows instead of leaving it running.
- `gip init --from-file` and `gip deploy guardrails` reject cross-Region
  inference profile IDs in `guardrails_model_include_list`, which CloudFormation
  rejects. A foundation-model ID also covers calls through cross-Region
  inference profiles (verified for `us.` with Claude Haiku 4.5, and for `eu.`
  and `global.` with Claude Sonnet 5 in eu-central-1 with the Classic tier,
  LIVE_VALIDATION LV-20).
- Re-running `gip init` on an existing profile no longer turns server-side
  metering off. The wizard restores the profile's metering settings (enabled,
  mode, adoption), and turns metering off only when quota monitoring is off,
  which metering requires.
- `gip deploy --show-commands` exits 1 when it can't build a stack's command,
  such as for an out-of-range `max_session_duration`, instead of exiting 0.
- Server-side metering never accrued usage: the processor sent low-level
  DynamoDB AttributeValues through a resource client, which re-serialized
  them, so every `TransactWriteItems` failed (`operator: ADD, operand type:
  MAP`) and batches went to the DLQ. Metering mode `max` therefore enforced
  on client telemetry only. Redeploy the metering stacks. To recover
  accruals still in the `MeteringProcessorDLQ` (14-day retention), invoke
  the processor with each message body; deduplication makes this safe to
  repeat, and the usage accrues to the month in which it is processed.
- `gip deploy quota` failed for generic OIDC providers whose issuer has a
  path (for example a Cognito user pool, a Keycloak realm or OneLogin's
  `/oidc/2`): the quota JWT authorizer took `https://<domain>` as its issuer,
  and API Gateway rejected it as an invalid issuer. `gip deploy quota` now
  uses `oidc_issuer_url` for generic profiles, as the auth stack already did.
  Profiles without it keep the previous value.
- A model ID with no rate in `shared/pricing.py` (one that names no Claude
  family and is not an OpenAI model or an application inference profile, for
  example an Amazon Nova, Meta Llama or Qwen ID, or an invocation log record
  without a model ID) was priced at Claude Sonnet rates with no log line. The
  quota monitor and the metering processor now log one warning per model ID
  per function instance (`"event": "unknown_model_default_family"`, with the
  model ID cut to 256 characters, the policy and the rate family used), for
  up to 1,000 distinct such IDs per function instance; the next one logs one
  `unknown_model_warning_limit_reached` line, and later ones are priced the
  same way without a line, because the quota monitor takes the model ID from
  client telemetry. The same line is an embedded metric, `UnknownModelPriced`
  in `GIP/Pricing` with a `FunctionName` dimension, and the quota-monitoring
  and quota-metering stacks each gain an alarm on it for their own function
  (counted in `assets/docs/RESOURCE_INVENTORY.md`).
  A new `UnknownModelPolicy`
  parameter on both stacks chooses the rates for such IDs: `default_family`
  (the default, Claude Sonnet rates as before), `zero_and_warn` (zero, so the
  usage never counts toward a USD budget) or `max_family_and_warn` (the highest
  short-context rate per token type in the price table, today the Claude Opus
  4 / 4.1 rates).
  A model ID that has a rate keeps its family and rates under every policy.
  The Athena analytics views keep their own rates: they still price these
  models at Sonnet rates with no warning, and the parameter does not apply to
  them. See
  [Models without a known rate](assets/docs/QUOTA_MONITORING.md#models-without-a-known-rate).
  Three older cases are unchanged and stay visible in the function logs only,
  with no metric and no alarm: an OpenAI ID that is not in the rate table
  (priced at the GPT-6 Astra US Geo rate, `unpriced_openai_model`), a legacy
  model past its extended-access date with no premium configured (priced at
  its standard rate, `unpriced_extended_access`) and an application inference
  profile ARN (priced at 0).
  The alarms and the metric are not live-tested.
  **Upgrade note.** Redeploy the quota stack, and the metering stacks if you
  use them, to get the parameter, the alarms and the new function code. With
  nothing else changed, every cost figure and budget decision stays the same.
  What changes is that a model without a rate now writes a warning line to the
  function's log, and the quota stack's alarm notifies the quota alert topic
  when the function first prices such a model, and again only after the alarm
  has returned to OK (the metering alarm notifies `AlarmTopicArn` when set).
  `gip deploy quota` and
  `gip deploy metering` do not pass `UnknownModelPolicy`, so a value set on the
  stack returns to `default_family` the next time either command updates it.
  The redeployed quota stack and each metering stack gain one CloudWatch
  alarm, `$0.10` a month each at the US East list price (per Region for
  metering), and the `UnknownModelPriced` metric costs nothing in a month in
  which no model without a rate is priced and at most `$0.30` per function
  otherwise. The planning figures in `assets/docs/COST_ESTIMATES.md` rise with
  this release because they now count every alarm of both stacks and the
  per-user drift metric: the quota monitoring floor from about `$1.00` to
  `$1.40` a month, the metering floor from `$0.40` to `$0.50` a Region, and
  metering's per-user cost from about `$0.003` to `$0.30` a month; only the
  one alarm per stack is new in this release.
- `QUICK_START.md` named the APAC inference-profile prefix `ap.`; it is `apac.`.
  `QUICK_START.md` and `assets/docs/DEPLOYMENT.md` named an `--api` flag that
  `gip test` does not have; both now name `gip validate`.
  `assets/docs/CLI_REFERENCE.md` said an answers file written by
  `gip init --export-answers` reproduces the profile exactly. Profile fields
  that have no answers key (`quota_fail_mode`, `restrict_to_anthropic_models`
  and `federated_role_arn` among them) are not
  in the export: they keep their values when the file is imported over the
  profile with `--force` and take their defaults in a new profile. The
  reference now says so; the behaviour is unchanged.
  `assets/docs/MULTI_ACCOUNT.md` cited template and source line numbers that had
  moved; it now names the parameter, statement, resource or function instead.
  `README.md` said Claude Desktop set up with `gip cowork generate` gets the
  "same quotas"; it now says the quota check is the same and that Claude
  Desktop usage is not counted toward per-user budgets on that path.
  `assets/docs/BLOG_COMPANION.md` said the Region
  allow-list of a global profile is every commercial Region the sample lists;
  it is the destination Regions of the model's global profile, which for some
  models, not all, is that whole list. `assets/docs/CLI_REFERENCE.md` did not
  list `--groups` (`-g`) for `gip quota show` and `gip quota usage`, and
  `assets/docs/LAUNCH_STACKS.md` did not say that the guardrails template's
  default, an empty `ModelIncludeList`, applies the guardrail to every model
  in the account and Region; both do now.

- **No "/ 0 tokens" line in quota messages for a dollar budget.** When a policy
  has a dollar budget and no monthly token limit, the quota API reports the
  token limit as 0, and credential-process (Python and Go) printed
  `Monthly: 1,234,567 / 0 tokens (0.0%)` under the block message, and in the
  80% and 90% warning of a policy that also has a daily token limit (a dollar
  budget alone raises no such warning); the browser quota page drew a monthly
  token bar against 0.
  Those lines and the bar now appear only for a token limit above 0; the block
  message keeps its dollar figures. The Python client also printed a token limit
  from the quota API as `1,000,000.0 tokens`; it now prints `1,000,000 tokens`,
  as Go does. `gip quota import --dry-run` prints `Would create:` and
  `Would update:` (was `Would Created:` and `Would Updated:`). The emergency
  procedure in `RUNBOOKS.md` re-set the default policy with a token limit; it
  now gives the dollar-budget command first and says which to use for which
  default. The quota API response is unchanged. Unit-tested. Run live in one
  configuration (LIVE_VALIDATION LV-20: the Go credential-process on macOS
  arm64, a dollar budget in `block` mode): the block message kept its dollar
  figures, with no `Current Usage` section and no "/ 0 tokens" line. Not
  live-tested: the 80% and 90% warnings, the browser quota page, the Python
  client, `gip quota import --dry-run` and `RUNBOOKS.md`.

- **`gip package` no longer tells a sidecar profile to deploy the central
  collector.** For a profile with `monitoring_mode: sidecar`, the packaging
  check printed `Monitoring enabled but no otel_collector_endpoint configured.
  Run 'gip deploy monitoring' first.`, although sidecar mode sends client
  telemetry through the collector on each machine, needs no endpoint, and
  `gip deploy monitoring` refuses a sidecar profile. The warning is now given
  only for central monitoring, which is also the mode of a profile without
  `monitoring_mode`. The README and `COMPONENTS.md` stack tables, the upgrade
  order in `RUNBOOKS.md`, the troubleshooting row about a missing endpoint and
  the IAM Identity Center guide's list of what `gip deploy` deploys now say
  that the monitoring (collector) stack is for central mode only.
  Unit-tested; not live-tested. No upgrade action.

### Known limitations

- **`gip status` on Windows reports the local sidecar collector as not
  installed.** It looks for `~/gip/otelcol` without the `.exe` suffix. The
  collector itself starts and exports; `Get-Process otelcol` shows it.
- **With `credential_storage: session`, a new Claude Code session does not
  re-check the quota.** credential-process writes the credentials to
  `~/.aws/credentials`, and an AWS SDK uses the keys there without running it,
  so a block takes effect only when something runs credential-process for the
  profile. In the run recorded as LIVE_VALIDATION LV-20 (sidecar monitoring),
  the first prompt after a block was answered, and the block took effect when
  the sidecar collector ran credential-process for its own profile. By the
  code and not run: without a sidecar, a blocked user keeps working until those
  credentials expire. A lower `max_session_duration` shortens that; with
  `credential_storage: keyring`, a new session runs credential-process (by the
  code; not live-tested). See `QUOTA_MONITORING.md` (Periodic Quota Re-Check).
- **`gip quota usage` and the quota alerts show the client figure.** With
  server-side metering in `max` mode, a block is decided on the higher of the
  client and the server figure, so a user can be blocked while
  `gip quota usage` shows less than the limit, or nothing for a user with no
  client telemetry; the quota monitor's alerts use the client figure too. In
  the run recorded as LIVE_VALIDATION LV-20 it showed 2,937% for a block at
  11,077%, and $0.00 for a block at 221%. The enforced figure is in the block
  message, which credential-process prints and `gip validate --quota` repeats,
  for a user over a blocking limit.
- **Sidecar mode: a new user's first short session can be missing from client
  telemetry.** Observed once in a test deployment: a 13-second first session
  after the package was installed ended 2 seconds before the user's collector
  started, and none of its client telemetry arrived, so neither the metrics nor
  the quota monitor saw it; the next session arrived complete, and server-side
  metering counted the calls of both. From a reading of the code, not traced at
  run time: the telemetry headers helper starts the collector in the background
  and does not wait for it, so a short session can finish exporting before the
  collector listens. Later sessions need no action; a quota that must count
  every call should use server-side metering. See the sidecar section of
  `assets/docs/MONITORING.md`.

### Documentation

- `assets/docs/COST_ESTIMATES.md` counts every CloudWatch alarm and metric of the
  quota-monitoring and quota-metering stacks. The quota monitoring row was the
  alert-topic key alone and is now about `$1.40` a month with default
  parameters (four standard alarms, `$0.40`, and the `$1.00` key); the metering
  row rises from `$0.40` to `$0.50` a Region (five standard alarms; the
  bedrock-mantle Metrics Insights alarm is still excluded) and from about
  `$0.003` to about `$0.30` per user a month, for the `MeteringDrift` metric
  that the quota monitor publishes for each metered user. Each row says which
  configuration its figure is for, the CloudWatch rates are cited with their
  date, and the note under the scenario tables says what to add to them.
- `assets/docs/RESOURCE_INVENTORY.md` and `QUOTA_MONITORING.md` name the
  unknown-model alarms by logical ID (`QuotaMonitorUnknownModelAlarm`,
  `MeteringUnknownModelAlarm`), with what each means when it fires and what to
  do; the metering stack's note counted five alarms where it has six.
- The credential-flow diagram's Amazon Bedrock note covers Global inference
  profiles: a request may be processed in other Regions of the geography or,
  for a Global profile, in any supported commercial Region. The README alt text
  describes the note.
- Under the module-selection screenshot (README and `CONSOLE.md`), one sentence
  says that the Bedrock Guardrails card now describes the enforcement as
  covering the models the profile configures, until the screenshot is retaken.
- The generic OIDC provider guide describes the thumbprint-list case as what
  `gip deploy auth` handles: IAM refuses to remove an OIDC provider's
  thumbprint list, so the command reads the current list and passes it back
  unchanged. The guide no longer calls this verified live; `LIVE_VALIDATION.md`
  has no entry for it.
- `HARDENING_REVIEW.md` says that no GitHub workflow of this repository runs
  the strict documentation build, which is run locally, and that its file and
  line citations give the code as it was when each finding was written.
- ADR-0012, ADR-0017, ADR-0019, ADR-0023, ADR-0031 and the ADR index spell out
  labels a reader outside the project could not resolve: how the options were
  reviewed, parity with the per-user memory of Anthropic's own Claude apps, the
  data protection impact assessment, and the repository owner. ADR-0019 maps
  its deferred items B1 to B6 onto the known limitations L1 to L6 of
  `MULTI_ACCOUNT.md`. No decision, status or date changes.
- The Decisions section of the documentation site lists every ADR; ADR-0028,
  ADR-0029 and ADR-0031 to ADR-0037 were reachable only from the index page.
- The security hooks' configuration note and README state the license the same
  way: the author contributed this copy under MIT-0, the license of this
  repository, while the original source is Apache-2.0. The note had said MIT.
- The README's comparison with Claude Apps Gateway lists what the gateway does
  not include today, without speculating on its future.
- `APPS_GATEWAY.md` covers Amazon Cognito as the gateway's identity provider:
  `oidc.groups_claim` for Cognito's `cognito:groups` claim, the
  `scopes: [openid, email, profile]` override that the upstream sample
  documents, the gateway's rejection of an id_token whose `email_verified` is
  `false`, the app client's read access to `email_verified`, Cognito's
  documented refresh-token behavior, and how the AWS page and the upstream
  sample differ on what requesting `offline_access` does. This sample's live
  validation has not run Cognito as the gateway's identity provider. The
  Cognito user pool guide links to it.
- `APPS_GATEWAY.md` now has the decision table that the README and
  DEPLOYMENT_PATHS point to, comparing Claude Apps Gateway and credential-process
  on clients, when a spend block takes effect, limit scopes (neither has a
  per-model limit), store-outage behavior, AWS cost attribution in CUR 2.0 and
  Cost Explorer, the spend figure, identity providers, what you operate and
  support status. A new AWS cost attribution section covers per-developer
  sessions through the gateway's `assume_role` with `session_name` (gateway on
  Claude Code v2.1.281 or later) and per-team application inference profiles,
  and a table of how credential-process attributes cost per user in each
  federation mode (Direct STS, Cognito Identity Pool, IAM Identity Center),
  none of it observed in billing data by this sample's live validation. COST_ATTRIBUTION's IAM
  Identity Center note now says ABAC attributes are for tag-based visibility,
  and its section 3 now says session tags are activated as IAM principal tags
  and appear with the `iamPrincipal/` prefix in CUR 2.0, as AWS documents.
  The README, QUICK_START, DEPLOYMENT_PATHS and ADR-0003/0007 no longer say
  that per-user CUR attribution requires credential-process.
- QUOTA_MONITORING states what server-side metering does with Claude Apps
  Gateway traffic. The processor does not filter on the calling role, so a
  gateway Bedrock upstream with `assume_role` and `session_name: email`, in an
  account and Region where the metering stack runs, adds that developer's
  gateway usage to their quota row, and `max` mode then counts it toward their
  credential-process token budget. It also counts toward a cost budget, except
  for calls through an application inference profile ARN, which the processor
  prices at 0. The shared `claude-apps-gateway` session and `sub` session names
  go to the unattributed bucket. New tests in `test_metering_processor.py`
  cover the processor's session-name to row mapping without changing metering
  behavior, and LIVE_VALIDATION adds LV-19 for the live check.
- The Claude Apps Gateway sync workflow (`sync-claude-apps-gateway.yml`) is
  described as on demand, which it is: a maintainer starts it. `APPS_GATEWAY.md`,
  the vendor README, LIVE_VALIDATION and ADR-0035/0036 no longer call it weekly
  or scheduled, and `APPS_GATEWAY.md` shows how to start it.
- RUNBOOKS offboarding: IdP deactivation stops sign-ins and refreshes, but a
  cached, unexpired ID token can still be exchanged for credentials, so the
  per-user deny stays in place for that window too; a lowered
  `MaxSessionDuration` applies only to new sessions, so the retention count uses
  the previous value; Cognito identity-pool credentials last one hour (enhanced
  flow), not the 8 hours the timeline said.
- Follow-up consistency fixes: HARNESSES no longer says a managed default model
  alone locks Claude Code's model. QUOTA_MONITORING: the periodic quota re-check
  runs only when credential-process runs, so a block doesn't end a running
  session; Claude Desktop usage isn't counted toward individual quotas (the old
  "CoWork support" note said otherwise); the drift thresholds aren't stack
  parameters yet. RUNBOOKS: how long to keep the per-user deny, and AWS's
  documented controls for Claude Desktop's short-term API key. README, Quick
  Start and Deployment Paths: the macOS and Linux installer needs `python3`.
  GUARDRAILS cites the enforced guardrails FAQ on quota consumption. COWORK_3P:
  Desktop uses the credential helper by default, not the AWS profile.
- Managed settings wording now matches Claude Code's behavior: a managed
  `model` is a default, not a lock (`--model` and `ANTHROPIC_MODEL` still pick
  the session model; only `availableModels` restricts the choice). The
  `gip init` prompt for `lock_default_model`, the `--managed` help, the
  installer messages, the harness notes and the README, CLI Reference,
  Deployment and Harnesses docs no longer say managed settings are
  "non-overridable" or lock the model. (The new `restrict_model_selection`
  setting adds a restriction; see Added.)
- Heading anchors on QUOTA_MONITORING (server-side metering) and CLI_REFERENCE
  (cross-arch macOS build) now use `<a id>` tags, so links to them work on
  GitHub as well as on the docs site; GitHub ignores `{#id}` heading suffixes.
- RUNBOOKS offboarding: added a per-user cut-off (inline deny on the role for
  the user's `aws:userid`) and removed the claim that per-user STS revocation
  isn't possible. QUOTA_MONITORING: content-logging accounts should use a
  dedicated inference account or CUR 2.0. DEPLOYMENT: managed settings bind
  Claude Code only and local admins can edit them; the installer stops on a
  foreign `managed-settings.json`. GUARDRAILS: comprehensive message guarding
  re-evaluates the whole conversation each turn for billing and quotas.
- The README, Quick Start and Deployment Paths no longer list CI usage as a
  reason to choose the credential-process architecture: both sign-in paths
  need a person (OIDC browser sign-in with PKCE, IAM Identity Center device
  authorization). The README's Authentication Modes section now says how to
  handle unattended workloads (their own scoped IAM role).
- Replaced high-level cost guidance with a cited scenario model covering cached
  and uncached usage, topology-dependent infrastructure floors, optional
  component add-ons, CRIS pricing ambiguity, and runtime-dependent exclusions.
- Added an account-local inference-cell architecture and an evidence-dated
  eight-region deployability matrix covering CRIS residency, regional model
  subsets, optional AgentCore content-service location, and validation limits.
- Docs truth pass — fixed stale and contradictory documentation (`036ac09`).
- Replaced the CHANGELOG stub with this Keep-a-Changelog file.

### Security hardening

- Go binaries spawn child processes through one audited site,
  `internal/proc`, built on `os.StartProcess`: `$BROWSER` launches and the
  otel-helper's call to its sibling `credential-process` now require an
  absolute executable path (a `$BROWSER` value is resolved with `LookPath`
  first, so PATH lookups keep working; a relative path can no longer resolve
  against the working directory). Timeout-kill semantics for the
  credential-process call are unchanged.
- The localhost quota-status page and the OIDC callback page are rendered
  with `html/template` instead of string formatting plus manual escaping;
  the markup is unchanged and the quota API message is still escaped.
- Removed `source/tests/docker-compose.test.yml` (an unreferenced Dec-2025
  scratch environment that piped `curl` into `bash`); CONTRIBUTING.md carries
  an equivalent `docker run` one-liner.
- Tests: the confidential-client thumbprint test asserts the `x5t#S256`
  header directly (the provider never emits SHA-1 `x5t`); test subprocess
  helpers delegate to the CLI's audited `cli.utils.proc` choke point (or
  mirror its form where the package is not importable); IdP/HTTP stubs emit
  JSON via `encoding/json`. No behavior change.
- **CloudFormation (`deployment/infrastructure/`): every scan change is an
  in-place stack update** — no logical ID is renamed or removed, no resource is
  replaced, and no new parameter is required. The integrated tree adds
  `QuotaAlertTopicPolicy` (quota-monitoring) and `LoggingBucketPolicy`
  (codebuild-windows, distribution, presigned-s3-distribution), while retaining
  MAIN's key contracts: `QuotaAlertTopicKey`/`QuotaAlertTopicKeyAlias`,
  `LifecycleAlertTopicKey`/`LifecycleAlertTopicKeyAlias`, and the unconditional
  `CuratorTopicKey`/`CuratorTopicKeyAlias` shared by the skills topic and DLQ.
  There is no `SkillsRegistryKey` resource. Deployers of the quota,
  model-lifecycle and skills stacks need KMS key administration (at least
  `kms:CreateKey`, `kms:CreateAlias`, `kms:PutKeyPolicy`,
  `kms:EnableKeyRotation`; `kms:ScheduleKeyDeletion` to delete the stack) and
  `sns:SetTopicAttributes` for the topic policies; see
  `assets/docs/RESOURCE_INVENTORY.md`.
- **Alert topics are encrypted with a stack-owned KMS key** (`gip-quota-alerts`,
  `gip-model-lifecycle-alerts`, `<stack>-pending-approval`). The quota and
  model-lifecycle keys are conditional on creating their topics; the skills
  stack always creates exactly one `CuratorTopicKey` because its distributor
  DLQ also uses it, and the topic reuses that key when created. The AWS-managed
  `aws/sns` key cannot be used because its key policy cannot grant CloudWatch
  alarms or EventBridge. Cost: USD 1/month per created customer-managed key,
  rising to USD 3/month after two annual rotations; `gip deploy` with quota,
  model-lifecycle and skills creates two (quota + skills; model-lifecycle reuses
  the quota topic). Enabling memory without an external key adds one. Delivery
  fixes shipped with it: the quota topic gains
  the topic policy it never had (CloudWatch alarms and, for the model-lifecycle
  Health rule that `gip deploy` points at this topic, EventBridge), and the
  model-lifecycle topic policy also admits its error alarm. The lifecycle
  Lambda is granted key use through SNS for a reused encrypted topic.
  **UPDATE window:** CloudFormation may re-encrypt a topic seconds before the
  publishing Lambda role receives its key grant (the role references the topic,
  so the order cannot be forced without a cycle); when model-lifecycle reuses
  the quota topic, the window spans the two stack updates. One missed
  alert at most; alarms re-evaluate on their period.
- **Dead-letter queues use `KmsMasterKeyId`** instead of `SqsManagedSseEnabled`:
  the AWS-managed `aws/sqs` key on the five possible Lambda-only DLQs (no IAM
  change, no key cost; KMS request charges are expected to stay inside the
  20k/month free tier for normally-empty queues but are not guaranteed zero), and the
  skills stack key on `DistributorDeadLetterQueue`, whose second writer is
  EventBridge. Same UPDATE window as above for the distributor role's grant
  (seconds); a Lambda failure whose DLQ write lands in it is reported as
  `DeadLetterErrors` and re-rendered by the next 15-minute run.
- **CodeBuild artifacts** are written with SSE-KMS under the AWS-managed
  `aws/s3` key (`EncryptionKey` set explicitly; `EncryptionDisabled` removed)
  instead of the build bucket's SSE-S3 default. Same-account readers
  (`gip package`, `gip distribute`, CI) are covered by that key's policy via
  S3; no IAM change. **Unverified live:** one build + one download after the
  update.
- Quota DynamoDB tables name `alias/aws/dynamodb` in `SSESpecification` (the
  key `SSEType: KMS` already selected; no change to data or cost).
- **Server-access-log delivery repaired** for the codebuild, distribution and
  presigned-s3-distribution log buckets: they had no bucket policy, so with
  S3 Object Ownership enforced (the default since April 2023) log delivery
  was silently dropped. Each gains a `logging.s3.amazonaws.com` `s3:PutObject`
  grant scoped by `aws:SourceAccount` + `aws:SourceArn` and a TLS-only deny.
  The existing analytics, skills-registry, CloudFormation-artifact and landing-
  page log policies now also bind `aws:SourceArn` to their actual source
  buckets, preventing another same-account bucket from injecting log objects.
  **UPDATE caveat:** CloudFormation `PutBucketPolicy` replaces any policy a
  customer attached to these log buckets by hand.
- **The upstream Claude Apps Gateway subtrees are no longer tracked**
  (ADR-0036). `vendor/aws-samples/anthropic-on-aws/{claude-apps-gateway,
  claude-apps-gateway-bootstrap}` (65 files) are removed from the repository
  and gitignored; `UPSTREAM.json`, `LICENSE`, and `README.md` remain committed.
  `UPSTREAM.json` keeps the pin (repository, commit, tree ids) and records the
  versioned `git-tree-sha1-v1` verification format.
  `scripts/fetch-claude-apps-gateway.sh` materializes the pinned commit with
  plain `git`, reconstructs Git trees from every path/type/executable
  mode/symlink target/file byte, and removes what it wrote on any mismatch
  (`--verify`, `--clean`, `--print-tree-id`). Unsupported filesystem types are
  rejected, and verification uses only isolated temporary Git state.
  `scripts/sync-claude-apps-gateway.sh` now only proposes a pin (rewrites
  `UPSTREAM.json` and the `LICENSE` copy); the on-demand sync workflow tests the
  materialized pin and opens a PR that changes the pin only and links the
  upstream diff. **Operator change:** run `scripts/fetch-claude-apps-gateway.sh`
  before `cd vendor/aws-samples/anthropic-on-aws/claude-apps-gateway` (needs
  `git`, `jq`, github.com). Rollback: check out the previous `UPSTREAM.json`,
  `--clean`, fetch. The committed mirror had drifted from the recorded pin
  (two example JWT secrets rewritten by an earlier secrets cleanup); the fetch
  restores upstream's exact bytes.
