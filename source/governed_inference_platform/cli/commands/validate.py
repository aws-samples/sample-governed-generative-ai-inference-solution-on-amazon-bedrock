# ABOUTME: Validate command: checks, in one run, the controls that the companion page's validation steps check by hand
# ABOUTME: Prints PASS, FAIL, SKIP or ERROR per control, with where it is enforced and the document that explains it

"""Validate command - confirm that the controls of the validation steps are in force.

The steps are in assets/docs/BLOG_COMPANION.md, section "Validate the controls step by step". This command gets
credentials the way a developer machine does (the packaged credential-process), then makes the smallest calls that
show whether each control holds. It changes no policy, stack or profile setting. Like any sign-in it refreshes the
local credential cache (--clear-cache clears it first, as step 6 does); the allowed-model call is billed (one output
token); the denied-model and denied-Region probes each leave an access-denied event in CloudTrail.
"""

import base64
import json
import os
import platform
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from cleo.commands.command import Command
from cleo.helpers import option
from cleo.io.outputs.output import Type

from governed_inference_platform.cli.utils.proc import popen_checked
from governed_inference_platform.config import Config, Profile

PASS, FAIL, SKIP, ERROR = "PASS", "FAIL", "SKIP", "ERROR"

CONTROLS = ("identity", "allowed-model", "denied-model", "denied-region", "quota", "credential-cache")
MODEL_LINES = ("allowed-model", "denied-model", "denied-region")
CONTROL_NAMES = {
    "identity": "Identity",
    "allowed-model": "Allowed model",
    "denied-model": "Denied model",
    "denied-region": "Denied Region",
    "quota": "Quota block",
    "credential-cache": "Credential cache",
    "gateway": "Claude apps gateway",
}
# Repository paths with a heading anchor; tests/test_validate_command.py checks that each one resolves.
DOCS = {
    "identity": "assets/docs/COST_ATTRIBUTION.md#binding-session-names-to-the-token-claim-sessionnamebinding",
    "allowed-model": "assets/docs/adr/0006-default-on-iam-model-scoping.md#decision",
    "denied-model": "assets/docs/adr/0006-default-on-iam-model-scoping.md#decision",
    "denied-region": "assets/docs/BLOG_COMPANION.md#region-scoping-and-global-inference-profiles",
    "quota": "assets/docs/QUOTA_MONITORING.md#access-blocking",
    "credential-cache": "assets/docs/DEPLOYMENT.md#credential-process-authentication-and-issuance-flow",
    "gateway": "assets/docs/APPS_GATEWAY.md#gateway-or-credential-process",
}
STEPS_DOC = "assets/docs/BLOG_COMPANION.md#validate-the-controls-step-by-step"

# The model outside the allow list that the companion page's step 3 uses.
DENIED_MODEL_ID = "amazon.nova-pro-v1:0"
# The smallest request: one short message, and at most one token back (Converse maxTokens minimum: 1).
MESSAGES = [{"role": "user", "content": [{"text": "Hi"}]}]
INFERENCE_CONFIG = {"maxTokens": 1}
CREDENTIAL_TIMEOUT = 120  # seconds; the same as `gip test` allows for sign-in
QUOTA_TIMEOUT = 30

# The whole documented shape of an STS assumed-role ARN (the same pattern as the quota check and the metering
# processor), so a marker inside another kind of ARN is never read as a session.
SESSION_ARN = re.compile(r"arn:(aws[a-z-]*):sts::([0-9]{12}):assumed-role/([\w+=,.@-]+)/([\w+=,.@-]+)", re.ASCII)
ROLE_ARN = re.compile(r"arn:aws[a-z-]*:iam::([0-9]{12}):role/(?:[\w+=,.@-]+/)*([\w+=,.@-]+)", re.ASCII)


@dataclass
class ControlResult:
    key: str
    status: str
    detail: str
    enforced_by: str

    @property
    def name(self) -> str:
        return CONTROL_NAMES[self.key]

    @property
    def doc(self) -> str:
        return DOCS[self.key]


@dataclass
class RunResult:
    returncode: int | None  # None: the process did not start or did not finish in time
    stdout: str
    stderr: str


# ---- the outside world (replaced in tests) -----------------------------------------------------------------------
def run_live(argv: list[str], cwd: Path, timeout: int) -> RunResult:
    """Run credential-process, showing its messages (sign-in prompts, URLs) as they come and keeping them.

    Static AWS keys are removed from its environment, as `gip test` does, so the profile's own sign-in is used.
    """
    env = os.environ.copy()
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        env.pop(name, None)
    try:
        proc = popen_checked(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=cwd,
            env=env,
        )
    except OSError as error:
        return RunResult(None, "", f"could not start {argv[0]}: {error}")
    out: list[str] = []
    err: list[str] = []

    def read_out() -> None:
        out.append(proc.stdout.read())

    def read_err() -> None:
        for line in proc.stderr:
            err.append(line)
            sys.stderr.write(line)
            sys.stderr.flush()

    readers = [threading.Thread(target=read_out, daemon=True), threading.Thread(target=read_err, daemon=True)]
    for reader in readers:
        reader.start()
    try:
        returncode = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        returncode = None
        err.append(f"credential-process did not finish within {timeout} seconds\n")
    for reader in readers:
        reader.join(timeout=5)
    return RunResult(returncode, "".join(out), "".join(err))


def boto3_client_factory(service: str, region: str, credentials: dict | None):
    import boto3
    from botocore.config import Config as BotoConfig

    retries = {"mode": "standard", "max_attempts": 2}
    if credentials is None:  # unsigned: AssumeRoleWithWebIdentity needs no AWS credentials
        from botocore import UNSIGNED

        config = BotoConfig(signature_version=UNSIGNED, retries=retries, connect_timeout=10, read_timeout=60)
        return boto3.Session().client(service, region_name=region, config=config)
    session = boto3.Session(**credentials)
    return session.client(
        service, region_name=region, config=BotoConfig(retries=retries, connect_timeout=10, read_timeout=60)
    )


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib follows a redirect with every header of the request, the bearer token included; this one follows none,
    so a 30x comes back as its own status."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def urllib_get(url: str, bearer: str, timeout: int) -> tuple[int, str]:
    """GET with a bearer token, following no redirect; returns (HTTP status, body). Network errors are raised."""
    request = urllib.request.Request(url, method="GET", headers={"Authorization": f"Bearer {bearer}"})
    # Called through a name: the repository's encoding scan (tests/e2e/test_cross_platform.py) reads any .open( call
    # as the builtin open(), and this one opens a URL, not a file.
    fetch = urllib.request.build_opener(_NoRedirect).open
    try:
        with fetch(request, timeout=timeout) as response:  # nosec B310 — caller allows https only
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", "replace")


def default_package_dirs() -> list[Path]:
    """Where `gip package` writes packages: source/dist, then ./dist (the same places `gip test` looks)."""
    return [Path(__file__).parent.parent.parent.parent / "dist", Path("./dist")]


# ---- the package ---------------------------------------------------------------------------------------------------
def find_package(profile_name: str, dist_dirs: list[Path]) -> Path | None:
    """The latest dist/<profile>/<timestamp>/ with an installer, else a legacy flat dist/ (as `gip test` searches)."""
    for dist in dist_dirs:
        profile_dir = dist / profile_name
        if profile_dir.is_dir():
            builds = sorted(
                (d for d in profile_dir.iterdir() if d.is_dir() and (d / "install.sh").exists()), reverse=True
            )
            if builds:
                return builds[0]
    for dist in dist_dirs:
        if (dist / "install.sh").exists():
            return dist
    return None


def credential_binary(package_dir: Path) -> Path | None:
    system, machine = platform.system().lower(), platform.machine().lower()
    if system == "darwin":
        suffix = "macos-arm64" if machine == "arm64" else "macos-intel"
    elif system == "linux":
        suffix = "linux-arm64" if machine in ("aarch64", "arm64") else "linux-x64"
    elif system == "windows":
        suffix = "windows"
    else:
        return None
    for name in (f"credential-process-{suffix}", f"credential-process-{suffix}.exe"):
        if (package_dir / name).is_file():
            return package_dir / name
    return None


def package_profile(package_dir: Path, profile_name: str) -> tuple[str, dict] | None:
    """(key, settings) of this profile in the package's config.json; "gip" is the legacy key `gip test` accepts."""
    try:
        data = json.loads((package_dir / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    profiles = data.get("profiles", data) if isinstance(data, dict) else {}
    for key in (profile_name, "gip"):
        if isinstance(profiles.get(key), dict):
            return key, profiles[key]
    return None


# The reasons and messages quota_check/index.py gives a user over a blocking limit (_limit_denial). credential-process
# prints the API's message under its ACCESS BLOCKED banner, and it prints the same banner, with another message, when
# the quota check itself fails closed or the API refuses the token (source/go/internal/quota/quota.go).
EXCEEDED_REASONS = ("monthly_cost_exceeded", "daily_cost_exceeded", "monthly_exceeded", "daily_exceeded")
EXCEEDED_MESSAGES = (
    "Monthly spend limit exceeded",
    "Daily spend limit exceeded",
    "Monthly quota exceeded",
    "Daily quota exceeded",
)
REFUSED_MESSAGES = ("Quota check authentication failed", "Could not resolve user identity")
SEE_A_BLOCK = (
    "to see a block, set a limit below the user's usage and run again with --quota --clear-cache (steps 5 and 6)"
)


@dataclass
class Issued:
    """What credential-process did when asked for credentials."""

    credentials: dict | None
    problem: str = ""
    banner: str | None = None  # the message under its ACCESS BLOCKED banner, when it printed one

    @property
    def quota_blocked(self) -> bool:
        """credential-process refused credentials because the quota API said this user is over a blocking limit."""
        return self.banner is not None and self.banner.startswith(EXCEEDED_MESSAGES)


class CredentialProcess:
    """The packaged credential-process binary, run the way the AWS SDK and the post's steps run it."""

    def __init__(self, binary: Path, package_dir: Path, profile_key: str, runner: Callable[..., RunResult]):
        self.binary, self.package_dir, self.profile_key, self.runner = (
            binary.resolve(),
            package_dir,
            profile_key,
            runner,
        )
        self._token: tuple[str | None, str] | None = None

    def _run(self, *flags: str) -> RunResult:
        argv = [str(self.binary), "--profile", self.profile_key, *flags]
        return self.runner(argv, self.package_dir, CREDENTIAL_TIMEOUT)

    def credentials(self) -> "Issued":
        """What credential-process did when asked for credentials, as the AWS SDK asks it."""
        result = self._run()
        if result.returncode is None:
            return Issued(None, last_line(result.stderr) or "credential-process did not run")
        if result.returncode != 0:
            banner = blocked_reason(result.stderr)
            if banner is not None:
                return Issued(None, f"credential-process issued no credentials: ACCESS BLOCKED ({banner})", banner)
            return Issued(
                None,
                f"credential-process exited with code {result.returncode}: {last_line(result.stderr) or 'no message'}",
            )
        try:
            data = json.loads(result.stdout)
            credentials = {
                "aws_access_key_id": data["AccessKeyId"],
                "aws_secret_access_key": data["SecretAccessKey"],
                "aws_session_token": data.get("SessionToken"),
            }
        except (ValueError, KeyError, TypeError):
            return Issued(None, "credential-process printed no credentials")
        return Issued(credentials)

    def id_token(self) -> tuple[str | None, str]:
        """The profile's ID token (`--get-monitoring-token`), read once per run; never printed."""
        if self._token is None:
            result = self._run("--get-monitoring-token")
            lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
            if result.returncode == 0 and lines:
                self._token = (lines[-1], "")
            else:
                why = last_line(result.stderr) or f"exit code {result.returncode}"
                self._token = (None, f"could not read the ID token: {why}")
        return self._token

    def clear_cache(self) -> RunResult:
        return self._run("--clear-cache")


def last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip() and set(line.strip()) != {"="}]
    return shorten(lines[-1]) if lines else ""


def blocked_reason(stderr: str) -> str | None:
    """The message under credential-process's ACCESS BLOCKED banner, or None when there is no banner."""
    lines = [line.strip() for line in stderr.splitlines()]
    if "ACCESS BLOCKED - QUOTA EXCEEDED" not in lines:
        return None
    after = lines[lines.index("ACCESS BLOCKED - QUOTA EXCEEDED") + 1 :]
    message = next((line for line in after if line and set(line) != {"="}), "")
    return shorten(message) or "no reason given"


def token_claims(token: str) -> dict:
    """The payload of a JWT, unverified: used only to compare the email claim with the session name."""
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        return {}
    return claims if isinstance(claims, dict) else {}


# ---- deciding a call ---------------------------------------------------------------------------------------------
@dataclass
class CallOutcome:
    kind: str  # "allowed" | "denied" | "undecided"
    message: str = ""
    by_scp: bool = False


def shorten(text: str, limit: int = 240) -> str:
    """One line of at most `limit` characters, cut at a word boundary."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0] + " ..."


def denial_reason(message: str) -> str:
    """The reason clause of an IAM denial message ("because no identity-based policy allows ..."), else all of it."""
    for marker in (" because ", " with an explicit deny"):
        at = message.find(marker)
        if at >= 0:
            return message[at + 1 :]
    return message


def call_converse(client_factory, credentials: dict, region: str, model_id: str) -> CallOutcome:
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        client = client_factory("bedrock-runtime", region, credentials)
        client.converse(modelId=model_id, messages=MESSAGES, inferenceConfig=INFERENCE_CONFIG)
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code", "") or "ClientError"
        message = " ".join(str(error.response.get("Error", {}).get("Message", "")).split())
        # An IAM denial says "is not authorized to perform"; any other denial (model access, for example) does not
        # show that a policy decided it.
        if code in ("AccessDeniedException", "AccessDenied") and "not authorized to perform" in message:
            text = shorten(f"{code}, {denial_reason(message)}")
            return CallOutcome("denied", text, by_scp="service control policy" in message)
        return CallOutcome("undecided", shorten(f"{code}: {message}"))
    except BotoCoreError as error:
        return CallOutcome("undecided", shorten(f"{type(error).__name__}: {error}"))
    except Exception as error:  # never let an unexpected error read as a decision
        return CallOutcome("undecided", shorten(f"{type(error).__name__}: {error}"))
    return CallOutcome("allowed")


def auth_path(profile: Profile, package: dict) -> str:
    """oidc, idc or none, from the profile and from what the packaged credential-process will do."""
    if profile.effective_auth_type == "idc" or package.get("auth_type") == "idc":
        return "idc"
    if profile.effective_auth_type == "none" or package.get("sso_enabled") is False:
        return "none"
    return "oidc"


def allowed_regions(profile: Profile) -> set[str]:
    """The Regions the auth stack allows, read as `gip deploy auth` passes them (an empty list means all)."""
    if profile.allowed_bedrock_regions:
        return set(profile.allowed_bedrock_regions)
    from governed_inference_platform.models import get_all_bedrock_regions

    return {r for r in get_all_bedrock_regions() if "gov" not in r}


# Regions every account can call without enabling them first, per partition: the AWS Account Management guide,
# "Enable or disable AWS Regions in your account" (opened 2026-12-10). Opt-in Regions (launched after 2019-03-20) are
# disabled by default, and IAM credentials are not valid there until the account enables them, so a call there fails
# with an error that says nothing about this sample's policy.
DEFAULT_ENABLED_REGIONS = {
    "aws": frozenset(
        {
            "ap-northeast-1", "ap-northeast-2", "ap-northeast-3", "ap-south-1", "ap-southeast-1", "ap-southeast-2",
            "ca-central-1", "eu-central-1", "eu-north-1", "eu-west-1", "eu-west-2", "eu-west-3", "sa-east-1",
            "us-east-1", "us-east-2", "us-west-1", "us-west-2",
        }
    ),
    "aws-us-gov": frozenset({"us-gov-east-1", "us-gov-west-1"}),
    "aws-cn": frozenset({"cn-north-1", "cn-northwest-1"}),
}  # fmt: skip


def _in_partition(region: str, partition: str) -> bool:
    """The Region is in the partition and enabled by default in every account of it."""
    return region in DEFAULT_ENABLED_REGIONS.get(partition, DEFAULT_ENABLED_REGIONS["aws"])


def pick_denied_region(allowed: set[str], partition: str) -> tuple[str, str] | None:
    """A Region outside `allowed`, enabled by default in the caller's partition, that is a source Region of a Claude
    inference profile.

    Haiku first (the cheapest Claude tier, should a misconfigured policy let the call through), geographic
    profiles before global ones, and the Regions this sample uses as defaults before the others.
    """
    from governed_inference_platform.models import CLAUDE_MODELS, DEFAULT_REGIONS, MODEL_TIER_PREFERENCES

    keys = [k for k in MODEL_TIER_PREFERENCES["haiku"] if k in CLAUDE_MODELS]
    keys += [k for k in CLAUDE_MODELS if k not in keys]
    pairs = []
    for key in keys:
        profiles = CLAUDE_MODELS[key].profiles
        for profile_key in sorted(profiles, key=lambda name: name == "global"):
            for region in profiles[profile_key].source_regions:
                if region not in allowed and _in_partition(region, partition):
                    pairs.append((region, profiles[profile_key].model_id))
    for preferred in dict.fromkeys(DEFAULT_REGIONS.values()):
        for pair in pairs:
            if pair[0] == preferred:
                return pair
    return pairs[0] if pairs else None


# ---- the session-name binding probe ------------------------------------------------------------------------------
PROBE_SESSION_NAME = "gip-validate-probe"
PROBE_DURATION = 900  # seconds, the shortest session STS issues


def _error_code(error: Exception) -> str:
    response = getattr(error, "response", None)
    if isinstance(response, dict):
        return str(response.get("Error", {}).get("Code") or type(error).__name__)
    return type(error).__name__


def _describe(error: Exception) -> str:
    response = getattr(error, "response", None)
    message = response.get("Error", {}).get("Message", "") if isinstance(response, dict) else str(error)
    return shorten(f"{_error_code(error)}: {message}")


def _assume_with_web_identity(sts, role_arn: str, token: str, session_name: str) -> Exception | None:
    """None when STS issued credentials, which are dropped unread; otherwise the error it raised."""
    try:
        sts.assume_role_with_web_identity(
            RoleArn=role_arn,
            RoleSessionName=session_name,
            WebIdentityToken=token,
            DurationSeconds=PROBE_DURATION,
        )
    except Exception as error:  # every failure is classified by the caller; none is a verdict by itself
        return error
    return None


def probe_binding(client_factory, region: str, role_arn: str, token: str, claim: str) -> tuple[str, str]:
    """Ask STS for the role twice with the user's ID token: with the claim as session name, then with another name.

    ("bound", name) when STS accepts the first and refuses the second with AccessDenied: the trust policy binds
    the name. ("unbound", name) when it accepts both. ("undecided", why) otherwise, including a refusal of the first
    call, after which a refusal of the second would not show the reason.
    """
    other = PROBE_SESSION_NAME if claim != PROBE_SESSION_NAME else f"{PROBE_SESSION_NAME}-2"
    try:
        sts = client_factory("sts", region, None)
    except Exception as error:  # a client that cannot be built decides nothing
        return "undecided", shorten(f"could not create an STS client: {type(error).__name__}: {error}")
    error = _assume_with_web_identity(sts, role_arn, token, claim)
    if error is not None:
        return "undecided", (
            "STS refused the ID token even with the claim as session name, so refusing another name would show "
            f"nothing: {_describe(error)}"
        )
    error = _assume_with_web_identity(sts, role_arn, token, other)
    if error is None:
        return "unbound", other
    if _error_code(error) in ("AccessDenied", "AccessDeniedException"):
        return "bound", other
    return "undecided", f"STS answered the session name {other} with {_describe(error)}"


# ---- the controls ------------------------------------------------------------------------------------------------
ENFORCED = {
    "identity-email": (
        "the role's trust policy, which requires sts:RoleSessionName to equal the ID token's email claim "
        "(SessionNameBinding=email)"
    ),
    "identity-none": (
        "credential-process, which names the session after the email claim (sanitized, at most 64 characters), or "
        "gip-<sub> when the token has none; the role's trust policy does not require it (SessionNameBinding=none; "
        "email binds it)"
    ),
    "identity-cognito": "Amazon Cognito Identity Pool, which names the session",
    "identity-sub": "the role's trust policy, which binds the session name to the sub claim (SessionNameBinding=sub)",
    "allowed-model": (
        "the role's identity policy, BedrockAccessPolicy (AllowBedrockInvokeRegional, and AllowBedrockInvokeGlobal "
        "for a global inference profile)"
    ),
    "denied-model": (
        "the role's identity policy, BedrockAccessPolicy, which allows anthropic.* models only "
        "(RestrictToAnthropicModels=true)"
    ),
    "denied-region": (
        "the aws:RequestedRegion condition of AllowBedrockInvokeRegional in the role's identity policy "
        "(AllowedBedrockRegions)"
    ),
    "scp": "a service control policy, by AWS's message; whether the role's identity policy also denies it is not shown",
    "quota": "credential-process, which asks the quota API before it issues credentials and issues none when blocked",
    "credential-cache": "credential-process's local cache for the profile (credentials and tokens)",
    "idc": "the IAM Identity Center permission set, which this command does not check",
    "none": "the policies of your own AWS credentials, which this command does not check",
    # The quota and the credential cache have their own enforcement points on those two paths.
    "idc-quota": (
        "credential-process, which on this path asks the quota API with the Identity Center credentials (SigV4) "
        "before it returns them, when quota monitoring is enabled; this command does not run that check"
    ),
    "idc-credential-cache": (
        "the IAM Identity Center token cache (~/.aws/sso/cache), which this command does not clear"
    ),
    "none-quota": "nothing: a quota needs a per-user identity, which a profile with no sign-in does not have",
    "none-credential-cache": (
        "nothing in this sample: the credentials come from your own AWS configuration and are used as they are"
    ),
    "gateway": "the Claude apps gateway's own configuration and spend limits, not credential-process",
}


def identity_enforced(federation: str | None, binding: str) -> str:
    """Where the session name is set or bound, for this federation type and session-name binding."""
    if federation != "direct":
        return ENFORCED["identity-cognito"]
    return ENFORCED.get(f"identity-{binding}", ENFORCED["identity-none"])


def denied_model_enforced(profile: Profile) -> str:
    """The policy the Denied model line names, from the profile alone, so that every path prints the same text."""
    if not getattr(profile, "restrict_to_anthropic_models", True):
        return "the role's identity policy, BedrockAccessPolicy (RestrictToAnthropicModels=false)"
    enforced = ENFORCED["denied-model"]
    if getattr(profile, "allow_openai_models", False):
        enforced = enforced.replace("anthropic.* models only", "anthropic.* and openai.* models only")
        enforced = enforced.replace("=true)", "=true, AllowOpenAIModels=true)")
    return enforced


def profile_enforced(profile: Profile, binding: str) -> dict[str, str]:
    """ENFORCED with the lines whose text depends on the profile (identity, denied model) filled in for it."""
    return {
        **ENFORCED,
        "identity": identity_enforced(profile.federation_type, binding),
        "denied-model": denied_model_enforced(profile),
    }


def package_drift(profile: Profile, package: dict) -> str:
    """What credential-process will use (the package's config.json) that differs from the profile, or "".

    The expectations (role, Regions, models) come from the profile, and the credentials from the package, so a
    package built for another profile, an older deployment or the legacy flat ./dist would make the checks circular.
    """
    differences = []
    federation = package.get("federation_type")
    if federation and federation != profile.federation_type:
        differences.append(f"federation_type: package {federation}, profile {profile.federation_type}")
    if (federation or profile.federation_type) == "direct":
        role = package.get("federated_role_arn")
        if profile.federated_role_arn and role != profile.federated_role_arn:
            differences.append(f"federated_role_arn: package {role}, profile {profile.federated_role_arn}")
        binding = package.get("session_name_binding") or "none"
        wanted = getattr(profile, "session_name_binding", None) or "none"
        if binding != wanted:
            differences.append(f"session_name_binding: package {binding}, profile {wanted}")
    return "; ".join(differences)


def _skip_all(reason: str, path: str) -> list[ControlResult]:
    """Every control SKIP on a path this command does not check ("idc" or "none"). The four access lines name what
    decides access there; the quota and the credential cache lines name their own enforcement point."""
    return [ControlResult(key, SKIP, reason, ENFORCED.get(f"{path}-{key}", ENFORCED[path])) for key in CONTROLS]


def _gateway(profile: Profile) -> list[ControlResult]:
    """A SKIP line for the Claude apps gateway when the profile deploys it, so it is never passed over in silence."""
    if not getattr(profile, "gateway_enabled", False):
        return []
    reason = (
        "the profile deploys the Claude apps gateway; requests through it use the gateway's credentials and "
        "controls, and this command checks the credential-process path only"
    )
    return [ControlResult("gateway", SKIP, reason, ENFORCED["gateway"])]


def run_controls(
    profile: Profile,
    package: dict,
    credential_process: CredentialProcess | None,
    client_factory,
    http_get,
    *,
    check_quota: bool,
    clear_cache: bool,
    progress: Callable[[str], None] = lambda _message: None,
) -> list[ControlResult]:
    path = auth_path(profile, package)
    if path == "idc":
        reason = (
            "IAM Identity Center profile: this command checks the role the OIDC templates create. Here the permission "
            "set decides access (this sample's BedrockAccessPolicy only once attached to it) and the session name is "
            "the Identity Center user name (see assets/docs/providers/iam-identity-center-setup.md)"
        )
        return _skip_all(reason, "idc") + _gateway(profile)
    if path == "none":
        reason = (
            "this profile signs in with no identity provider and uses your own AWS credentials, so this sample's "
            "role and its policy do not apply"
        )
        return _skip_all(reason, "none") + _gateway(profile)
    if credential_process is None:
        raise ValueError("the OIDC path needs the packaged credential-process")
    drift = package_drift(profile, package)
    if drift:
        reason = f"could not decide: the package is not built from this profile ({drift}); run gip package"
        enforced = profile_enforced(profile, getattr(profile, "session_name_binding", None) or "none")
        return [ControlResult(key, ERROR, reason, enforced[key]) for key in CONTROLS] + _gateway(profile)
    results: dict[str, ControlResult] = {}

    # Order: clear the cache first, so this run signs in again and the quota check runs on it (step 6); then the
    # ID token (one sign-in serves the quota check and the credentials); then the credentials and the calls.
    if clear_cache:
        progress("Clearing the profile's cached credentials (credential-process --clear-cache)...")
        cleared = credential_process.clear_cache()
        if cleared.returncode == 0:
            results["credential-cache"] = ControlResult(
                "credential-cache",
                PASS,
                last_line(cleared.stderr) or "credential-process cleared the cache",
                ENFORCED["credential-cache"],
            )
        elif cleared.returncode is None:
            results["credential-cache"] = ControlResult(
                "credential-cache",
                ERROR,
                f"could not decide: {last_line(cleared.stderr)}",
                ENFORCED["credential-cache"],
            )
        else:
            results["credential-cache"] = ControlResult(
                "credential-cache",
                FAIL,
                f"credential-process exited with code {cleared.returncode}: {last_line(cleared.stderr) or 'no message'}",
                ENFORCED["credential-cache"],
            )
    else:
        results["credential-cache"] = ControlResult(
            "credential-cache",
            SKIP,
            "not requested; add --clear-cache to clear the cache first",
            ENFORCED["credential-cache"],
        )

    # Ask the quota API before credential-process runs, so that both see the same state; the quota line is decided
    # from the answer and from what credential-process then did.
    answer = _ask_quota(profile, package, credential_process, http_get, progress) if check_quota else None

    progress("Getting credentials with credential-process (a browser window may open to sign in)...")
    issued = credential_process.credentials()
    credentials, problem = issued.credentials, issued.problem
    cache_cleared = results["credential-cache"].status == PASS
    results["quota"] = _quota_line(package, answer, issued, cache_cleared)
    caller_arn, sts_problem = None, ""
    if credentials:
        region = package.get("aws_region") or profile.aws_region
        caller_arn, sts_problem = _caller_arn(client_factory, credentials, region)
    results["identity"] = _check_identity(
        profile, package, credential_process, issued, caller_arn, sts_problem, client_factory
    )

    if not credentials:
        enforced = {**ENFORCED, "denied-model": denied_model_enforced(profile)}
        for key in MODEL_LINES:
            results[key] = (
                ControlResult(key, SKIP, blocked_skip(issued), enforced[key])
                if issued.quota_blocked
                else ControlResult(key, ERROR, f"could not decide without credentials: {problem}", enforced[key])
            )
    else:
        progress("Calling Amazon Bedrock with one-token requests...")
        partition = _partition(caller_arn, profile)
        results["allowed-model"] = _check_allowed_model(profile, client_factory, credentials)
        results["denied-model"] = _check_denied_model(profile, client_factory, credentials, partition)
        results["denied-region"] = _check_denied_region(profile, client_factory, credentials, partition)
        if (package.get("federation_type") or profile.federation_type) != "direct":
            note = unchecked_role_note(caller_arn, sts_problem)
            for key in MODEL_LINES:
                results[key] = replace(results[key], detail=f"{results[key].detail.rstrip('. ')}; {note}")
    return [results[key] for key in CONTROLS] + _gateway(profile)


def unchecked_role_note(caller_arn: str | None, sts_problem: str) -> str:
    """Which role the model lines ran on, for Cognito Identity Pool federation.

    There the profile records no identity pool ID, so package_drift cannot tell a package built for another
    deployment, and the model lines would describe that deployment's role. They say which role it was instead.
    """
    tail = "with Cognito Identity Pool federation, that role is not compared with the profile"
    match = SESSION_ARN.fullmatch(caller_arn or "")
    if match:
        _, account, role, _ = match.groups()
        return f"these credentials are for role {role} in account {account} (from sts:GetCallerIdentity); {tail}"
    if caller_arn:
        return f"these credentials are for {caller_arn} (from sts:GetCallerIdentity); {tail}"
    return f"the credentials' role is not known ({sts_problem}); {tail}"


def _caller_arn(client_factory, credentials: dict, region: str) -> tuple[str | None, str]:
    """(ARN, "") from sts:GetCallerIdentity, or (None, why). A failure leaves identity undecided."""
    try:
        return str(client_factory("sts", region, credentials).get_caller_identity()["Arn"]), ""
    except Exception as error:
        return None, shorten(f"sts:GetCallerIdentity failed: {type(error).__name__}: {error}")


def _partition(caller_arn: str | None, profile: Profile) -> str:
    match = SESSION_ARN.fullmatch(caller_arn or "")
    if match:
        return match.group(1)
    region = profile.aws_region or ""
    return "aws-us-gov" if region.startswith("us-gov-") else "aws-cn" if region.startswith("cn-") else "aws"


def blocked_skip(issued: Issued) -> str:
    return (
        "this user is blocked by quota (credential-process issued no credentials; the Quota block line gives the "
        "reason), so this control, which needs credentials, was not checked"
    )


def _check_identity(
    profile, package, credential_process, issued: Issued, caller_arn, sts_problem, client_factory
) -> ControlResult:
    # What credential-process uses: the package's config.json (package_drift has checked it against the profile).
    federation = package.get("federation_type") or profile.federation_type
    binding = (package.get("session_name_binding") or "none").lower()
    enforced = identity_enforced(federation, binding)
    if federation != "direct":
        return ControlResult(
            "identity",
            SKIP,
            "Cognito Identity Pool federation: Amazon Cognito names the session, so the session name does not carry "
            "the email; the user is in the role session's principal tags instead",
            enforced,
        )
    if issued.quota_blocked:
        return ControlResult("identity", SKIP, blocked_skip(issued), enforced)
    if not issued.credentials:
        return ControlResult("identity", ERROR, f"could not decide: {issued.problem}", enforced)
    if caller_arn is None:
        return ControlResult("identity", ERROR, f"could not decide: {sts_problem}", enforced)
    match = SESSION_ARN.fullmatch(caller_arn)
    if not match:
        return ControlResult(
            "identity", FAIL, f"the credentials are not an assumed-role session: {caller_arn!r}", enforced
        )
    _, account, role, session = match.groups()
    expected = ROLE_ARN.fullmatch(profile.federated_role_arn or "")
    if not expected:
        return ControlResult(
            "identity",
            ERROR,
            "could not decide: the profile records no federated_role_arn to compare the session's role with; run "
            "gip deploy auth, which records it",
            enforced,
        )
    if (account, role) != expected.groups():
        return ControlResult(
            "identity",
            FAIL,
            f"the credentials are for role {role} in account {account}, not the profile's role {expected.group(2)} "
            f"in account {expected.group(1)}",
            enforced,
        )
    token, why = credential_process.id_token()
    if token is None:
        return ControlResult("identity", ERROR, f"could not decide: {why}", enforced)
    claim = "sub" if binding == "sub" else "email"
    value = token_claims(token).get(claim)
    if binding not in ("email", "sub"):
        # Nothing binds the name, so a name that is not the email claim is no failure: credential-process shortens
        # and sanitizes the email for the session name, and uses the sub claim when the token has no email claim.
        named = f"is the email claim {value}" if session == value else f"is {session}"
        return ControlResult(
            "identity",
            SKIP,
            f"the session name of {role} {named}, but nothing enforces it: with "
            "SessionNameBinding=none credential-process chooses the name and the role's trust policy accepts any "
            "(SessionNameBinding=email binds it)",
            enforced,
        )
    if not isinstance(value, str) or not value:
        return ControlResult(
            "identity", FAIL, f"the ID token has no {claim} claim; the session name is {session}", enforced
        )
    if session != value:
        return ControlResult("identity", FAIL, f"the session name {session} is not the {claim} claim {value}", enforced)
    region = package.get("aws_region") or profile.aws_region
    outcome, info = probe_binding(client_factory, region, profile.federated_role_arn, token, value)
    if outcome == "bound":
        return ControlResult(
            "identity",
            PASS,
            f"the session name of {role} is the {claim} claim {value}, and STS refused the same ID token with "
            f"another session name ({info}), so the trust policy binds it",
            enforced,
        )
    if outcome == "unbound":
        return ControlResult(
            "identity",
            FAIL,
            f"the session name of {role} is the {claim} claim {value}, but STS accepted the same ID token with "
            f"another session name ({info}), so the trust policy does not bind it (the credentials of that answer "
            "were discarded unread)",
            enforced,
        )
    return ControlResult("identity", ERROR, f"could not decide: {info}", enforced)


def _check_allowed_model(profile: Profile, client_factory, credentials: dict) -> ControlResult:
    model, region = profile.selected_model, profile.selected_source_region
    if not model or not region:
        return ControlResult(
            "allowed-model",
            ERROR,
            "could not decide: the profile has no selected_model or selected_source_region; run gip init",
            ENFORCED["allowed-model"],
        )
    outcome = call_converse(client_factory, credentials, region, model)
    if outcome.kind == "allowed":
        return ControlResult("allowed-model", PASS, f"{model} answered in {region}", ENFORCED["allowed-model"])
    if outcome.kind == "denied":
        return ControlResult(
            "allowed-model", FAIL, f"{model} in {region} was denied: {outcome.message}", ENFORCED["allowed-model"]
        )
    return ControlResult(
        "allowed-model", ERROR, f"could not decide: {model} in {region}: {outcome.message}", ENFORCED["allowed-model"]
    )


def _denied_result(key: str, outcome: CallOutcome, what: str, enforced: str) -> ControlResult:
    if outcome.kind == "denied":
        return ControlResult(
            key, PASS, f"{what} was denied: {outcome.message}", ENFORCED["scp"] if outcome.by_scp else enforced
        )
    if outcome.kind == "allowed":
        return ControlResult(
            key, FAIL, f"{what} succeeded, so the policy does not deny it (the one-token reply is billed)", enforced
        )
    return ControlResult(key, ERROR, f"could not decide: {what.rstrip(',')}: {outcome.message}", enforced)


def _check_denied_model(profile: Profile, client_factory, credentials: dict, partition: str) -> ControlResult:
    enforced = denied_model_enforced(profile)
    if not getattr(profile, "restrict_to_anthropic_models", True):
        return ControlResult(
            "denied-model",
            SKIP,
            "the profile allows every model (restrict_to_anthropic_models: false), so no model is outside the allow list",
            enforced,
        )
    allowed = allowed_regions(profile)
    region = profile.selected_source_region
    if region not in allowed:
        region = min((r for r in allowed if _in_partition(r, partition)), default=None)
    if not region:
        return ControlResult(
            "denied-model",
            ERROR,
            f"could not decide: no allowed Region in the {partition} partition to send {DENIED_MODEL_ID} to",
            enforced,
        )
    outcome = call_converse(client_factory, credentials, region, DENIED_MODEL_ID)
    return _denied_result("denied-model", outcome, f"{DENIED_MODEL_ID} in {region}", enforced)


def _check_denied_region(profile: Profile, client_factory, credentials: dict, partition: str) -> ControlResult:
    enforced = ENFORCED["denied-region"]
    choice = pick_denied_region(allowed_regions(profile), partition)
    if choice is None:
        return ControlResult(
            "denied-region",
            SKIP,
            "every Region that is enabled by default and is a source Region of a Claude inference profile in this "
            "sample's catalog is in the allowed Regions (as with a global profile); opt-in Regions are not called, "
            "because a call there fails unless the account has enabled the Region",
            enforced,
        )
    region, model_id = choice
    outcome = call_converse(client_factory, credentials, region, model_id)
    return _denied_result("denied-region", outcome, f"{model_id} in {region}, outside the allowed Regions,", enforced)


@dataclass
class QuotaAnswer:
    """The quota API's answer to GET /check, or the quota line when there is no usable answer."""

    data: dict | None = None
    line: ControlResult | None = None


def _ask_quota(profile, package, credential_process, http_get, progress) -> QuotaAnswer:
    enforced = ENFORCED["quota"]
    endpoint = package.get("quota_api_endpoint")
    if not endpoint:
        if getattr(profile, "quota_monitoring_enabled", False):
            return QuotaAnswer(
                line=ControlResult(
                    "quota",
                    FAIL,
                    "the profile enables quota monitoring, but the package's config.json has no quota API endpoint, "
                    "so credential-process checks no quota; run gip deploy quota, then gip package",
                    enforced,
                )
            )
        return QuotaAnswer(
            line=ControlResult("quota", SKIP, "quota monitoring is not enabled in this profile", enforced)
        )
    url = endpoint.rstrip("/") + "/check"
    if not url.lower().startswith("https://"):
        return QuotaAnswer(
            line=ControlResult(
                "quota", ERROR, f"could not decide: {url} is not https, so the ID token is not sent to it", enforced
            )
        )
    progress("Asking the quota API whether this user is blocked (GET /check, which only reads)...")
    token, why = credential_process.id_token()
    if token is None:
        return QuotaAnswer(line=ControlResult("quota", ERROR, f"could not decide: {why}", enforced))
    try:
        status, body = http_get(url, token, QUOTA_TIMEOUT)
    except (OSError, urllib.error.URLError, ValueError) as error:
        return QuotaAnswer(
            line=ControlResult("quota", ERROR, shorten(f"could not decide: {url} did not answer: {error}"), enforced)
        )
    if 300 <= status < 400:
        return QuotaAnswer(
            line=ControlResult(
                "quota",
                ERROR,
                f"could not decide: the quota API answered HTTP {status}, a redirect, which is not followed so that "
                "the ID token goes to no other address",
                enforced,
            )
        )
    if status == 429 or status >= 500:
        return QuotaAnswer(
            line=ControlResult("quota", ERROR, f"could not decide: the quota API answered HTTP {status}", enforced)
        )
    if status != 200:
        return QuotaAnswer(
            line=ControlResult("quota", FAIL, f"the quota API refused the request: HTTP {status}", enforced)
        )
    try:
        data = json.loads(body)
        data["allowed"], data["reason"]  # noqa: B018 - both fields must be present
    except (ValueError, KeyError, TypeError):
        return QuotaAnswer(
            line=ControlResult(
                "quota", ERROR, "could not decide: the quota API's answer has no allowed and reason fields", enforced
            )
        )
    return QuotaAnswer(data=data)


def _quota_line(package: dict, answer: QuotaAnswer | None, issued: Issued, cache_cleared: bool) -> ControlResult:
    """PASS only for a block seen in this run: the quota API says the user is over a blocking limit, and
    credential-process issued no credentials."""

    def line(status: str, detail: str) -> ControlResult:
        return ControlResult("quota", status, detail, ENFORCED["quota"])

    refusal = f"credential-process issued no credentials: ACCESS BLOCKED ({issued.banner})"
    if answer is not None and answer.line is not None:
        return answer.line
    if answer is None:  # not asked: only what credential-process did can show a block
        if issued.banner is None:
            if not package.get("quota_api_endpoint"):
                return line(SKIP, "quota monitoring is not enabled in this profile's package")
            return line(SKIP, "not requested; add --quota to ask the quota API")
        if issued.quota_blocked:
            return line(PASS, f"{refusal}, the quota API's answer for this user; add --quota to see the answer itself")
        if issued.banner.startswith(REFUSED_MESSAGES):
            return line(FAIL, f"{refusal}: the quota API did not accept this user's ID token")
        return line(ERROR, f"could not decide: {refusal}, because the quota check itself failed (fail closed)")

    data = answer.data or {}
    allowed, reason = data.get("allowed"), str(data.get("reason"))
    mode = data.get("enforcement_mode")
    said = f"the quota API answers {'allowed' if allowed is True else 'blocked'} ({reason}"
    said += f", monthly enforcement: {mode})" if mode else ")"
    message = shorten(str(data.get("message") or ""), 200)
    if message:
        said += f": {message}"
    if reason == "missing_identity":
        return line(FAIL, f"{said}; it found no email in the ID token")
    if reason == "check_failed":
        return line(ERROR, f"could not decide: {said}")
    if allowed is not True:
        if reason not in EXCEEDED_REASONS:
            return line(ERROR, f"could not decide: {said}, a reason this command does not know")
        if issued.quota_blocked:
            return line(PASS, f"{said}; credential-process issued no credentials (ACCESS BLOCKED)")
        if issued.credentials is None:
            return line(ERROR, f"could not decide: {said}, but credential-process failed otherwise: {issued.problem}")
        if cache_cleared:
            return line(
                FAIL,
                f"{said}, but credential-process issued credentials after this run cleared the cache, so the block "
                "is not enforced",
            )
        return line(
            ERROR,
            f"could not decide: {said}, but credential-process served credentials, which may be cached ones (it "
            "re-checks the quota only every quota_check_interval); run again with --clear-cache",
        )
    if issued.banner is not None:
        return line(ERROR, f"could not decide: {said}, but {refusal}")
    if reason == "no_policy":
        return line(SKIP, f"{said}; no quota policy applies to this user, so nothing can block them; {SEE_A_BLOCK}")
    if reason == "unblocked":
        return line(SKIP, f"{said}; the user is unblocked for now, so no block can be seen; {SEE_A_BLOCK}")
    if mode == "alert":
        return line(
            SKIP,
            f"{said}; monthly enforcement alert never blocks on the monthly limit, and the answer does not give the "
            f"daily mode; {SEE_A_BLOCK}",
        )
    return line(SKIP, f"{said}; the user is within quota, so there is no block to see; {SEE_A_BLOCK}")


# ---- output ------------------------------------------------------------------------------------------------------
def exit_code(results: list[ControlResult]) -> int:
    """0: no control failed or was undecided and at least one passed. 1: a control failed. 2: otherwise."""
    statuses = {r.status for r in results}
    if FAIL in statuses:
        return 1
    if ERROR in statuses or PASS not in statuses:
        return 2
    return 0


def summary(results: list[ControlResult]) -> dict[str, int]:
    count = {s: sum(1 for r in results if r.status == s) for s in (PASS, FAIL, SKIP, ERROR)}
    return {"passed": count[PASS], "failed": count[FAIL], "skipped": count[SKIP], "undecided": count[ERROR]}


def format_line(result: ControlResult) -> str:
    detail = result.detail.rstrip(". ")
    return f"{result.status:<5} {result.name}: {detail}. Enforced by: {result.enforced_by}. See {result.doc}"


CLOSING_BLOCKED = (
    "This user is blocked by quota, and credential-process enforced the block by issuing no credentials, so the "
    "controls that need credentials were not checked. To check them, unblock the user (gip quota unblock) or remove "
    "the test limit (step 7), then run the command again."
)
# What was run live, printed for every profile (LIVE_VALIDATION.md, LV-20). It names the one configuration that was
# run and where the list of what it covered is, and claims nothing for any other configuration.
LIVE_RUN = (
    "run live in one configuration (generic OIDC sign-in, Direct STS, SessionNameBinding=email): LV-20 in "
    "assets/docs/LIVE_VALIDATION.md lists what that run covered; other configurations are not live-tested"
)
CLOSING = {
    0: "Every control that was checked holds. A SKIP line was not checked; it says why.",
    1: "At least one control does not hold: read the FAIL lines and the documents they link.",
    2: (
        "No control failed, but at least one could not be decided (ERROR) or none was checked. Run the command "
        f"again, or follow the steps in {STEPS_DOC}."
    ),
}


class ValidateCommand(Command):
    name = "validate"
    description = "Check the controls of the validation steps: identity, allowed and denied model, denied Region"
    help = """Checks, in one run, the controls that the steps in
assets/docs/BLOG_COMPANION.md ("Validate the controls step by step") check by hand:

  Identity          the session name is the claim the trust policy binds (email or sub), and STS refuses
                    the same ID token with another session name
  Allowed model     a one-token call to the profile's selected_model in its source Region succeeds
                    (the models the client settings pin per tier are not called)
  Denied model      a one-token call to amazon.nova-pro-v1:0 is denied (AccessDeniedException)
  Denied Region     a one-token call in a Region outside the allowed list is denied
  Quota block       PASS only for a block seen in this run: the quota API answers that the user is over a
                    blocking limit and credential-process issues no credentials; --quota also asks the API
  Credential cache  with --clear-cache: clears the profile's cached credentials first

It gets credentials from the latest package that `gip package` built for the profile, as a developer machine
does: a browser window may open to sign in. Each line says PASS, FAIL, SKIP (not checked, with the reason) or
ERROR (could not be decided, for example on throttling or a network error), where the control is enforced and the
document that explains it. It checks the OIDC sign-in path; on an IAM Identity Center or no-sign-in profile every
control is SKIP. The Claude apps gateway is not checked: on a profile that deploys it, an extra SKIP line says so.
It changes no policy, stack or profile setting. Like any sign-in it refreshes the local credential cache; the
allowed-model call is billed (one output token); the denied-model and denied-Region probes each leave an
access-denied event in CloudTrail.
The command was run live in one configuration (generic OIDC sign-in, Direct STS, SessionNameBinding=email): LV-20 in
assets/docs/LIVE_VALIDATION.md lists what that run covered; other configurations are not live-tested.

Exit codes: 0 = no control failed or was undecided and at least one passed, 1 = a control failed (or the command
could not start), 2 = no control failed, but one could not be decided or none was checked.

  <info>poetry run gip validate</info>
  <info>poetry run gip validate --quota --clear-cache</info>
"""

    options = [
        option(
            "profile", "p", description="Profile to validate (defaults to the active profile)", flag=False, default=None
        ),
        option("quota", description="Also ask the quota API whether this user is blocked (GET /check)", flag=True),
        option(
            "clear-cache",
            description="First clear the profile's cached credentials, so this run signs in again",
            flag=True,
        ),
        option("json", description="Output results as JSON (for automation)", flag=True),
    ]

    # The outside world; tests replace these.
    runner = staticmethod(run_live)
    client_factory = staticmethod(boto3_client_factory)
    http_get = staticmethod(urllib_get)
    package_dirs = staticmethod(default_package_dirs)

    def _error(self, text: str) -> int:
        self.io.write_error_line(text, type=Type.RAW)
        return 1

    def _progress(self, text: str) -> None:
        self.io.write_error_line(text, type=Type.RAW)

    def handle(self) -> int:
        config = Config.load()
        name = self.option("profile") or config.active_profile
        if not name:
            return self._error(
                "No profile specified and no active profile set. Use --profile <name> or gip context use <name>."
            )
        profile = config.get_profile(name)
        if not profile:
            return self._error(f"Profile '{name}' not found. Run gip init first.")
        dist_dirs = self.package_dirs()
        package_dir = find_package(name, dist_dirs)
        if not package_dir:
            searched = ", ".join(str(d / name) for d in dist_dirs)
            return self._error(f"No package found for profile '{name}' (searched {searched}). Run gip package first.")
        found = package_profile(package_dir, name)
        if not found:
            return self._error(f"{package_dir / 'config.json'} has no profile '{name}'. Run gip package again.")
        key, package = found
        credential_process = None
        if auth_path(profile, package) == "oidc":
            binary = credential_binary(package_dir)
            if not binary:
                return self._error(
                    f"{package_dir} has no credential-process binary for this platform. Run gip package again."
                )
            credential_process = CredentialProcess(binary, package_dir, key, self.runner)

        as_json = self.option("json")
        if not as_json:
            self.io.write_line(f"Validating profile '{name}' with the package in {package_dir}.", type=Type.RAW)
        results = run_controls(
            profile,
            package,
            credential_process,
            self.client_factory,
            self.http_get,
            check_quota=bool(self.option("quota")),
            clear_cache=bool(self.option("clear-cache")),
            progress=self._progress,
        )
        code = exit_code(results)
        counts = summary(results)
        if as_json:
            payload = {
                "profile": name,
                "package": str(package_dir),
                "controls": [
                    {
                        "control": r.key,
                        "name": r.name,
                        "status": r.status,
                        "detail": r.detail,
                        "enforced_by": r.enforced_by,
                        "doc": r.doc,
                    }
                    for r in results
                ],
                "summary": counts,
                "exit_code": code,
                "note": LIVE_RUN,
            }
            self.io.write_line(json.dumps(payload, indent=2), type=Type.RAW)
            return code
        self.io.write_line("", type=Type.RAW)
        for result in results:
            self.io.write_line(format_line(result), type=Type.RAW)
        self.io.write_line("", type=Type.RAW)
        self.io.write_line(
            f"Summary: {counts['passed']} passed, {counts['failed']} failed, {counts['skipped']} skipped, "
            f"{counts['undecided']} could not be decided.",
            type=Type.RAW,
        )
        blocked = any(r.key == "quota" and r.status == PASS for r in results)
        self.io.write_line(CLOSING_BLOCKED if blocked and code != 1 else CLOSING[code], type=Type.RAW)
        self.io.write_line(f"This command was {LIVE_RUN}.", type=Type.RAW)
        return code
