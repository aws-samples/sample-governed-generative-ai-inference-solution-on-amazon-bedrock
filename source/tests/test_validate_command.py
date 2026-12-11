# ABOUTME: `gip validate` checks the controls of the companion page's validation steps, one line per control
# ABOUTME: Every AWS client, the credential-process binary and the quota API are fakes here; `gip test` is pinned

"""Tests for `gip validate`.

The command is driven end to end through the CLI application with three fakes in place of the outside world:
the packaged credential-process binary (`FakeCredentialProcess`), the AWS clients (`FakeAws`) and the quota API
(`FakeQuotaApi`). Nothing here calls AWS. `gip test` must stay as it was, so its option list is pinned to the
values on the base revision.
"""

import base64
import importlib
import json
import re
import shutil
import sys
import threading
import unicodedata
from pathlib import Path
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from cleo.testers.application_tester import ApplicationTester

from governed_inference_platform.cli import create_application
from governed_inference_platform.config import Config, Profile

REPO_ROOT = Path(__file__).resolve().parents[2]
EMAIL = "alice@example.com"
ACCOUNT = "123456789012"
ROLE = "BedrockCognitoFederatedRole"
ROLE_ARN = f"arn:aws:iam::{ACCOUNT}:role/{ROLE}"
SESSION_ARN = f"arn:aws:sts::{ACCOUNT}:assumed-role/{ROLE}/{EMAIL}"
ALLOWED_MODEL = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
US_REGIONS = ["us-east-1", "us-east-2", "us-west-2"]
# Regions enabled by default in every account, from the AWS Account Management guide, "Enable or disable AWS
# Regions in your account" (opened 2026-12-10). Any other commercial Region is opt-in.
DEFAULT_ENABLED = {
    "ap-northeast-1", "ap-northeast-2", "ap-northeast-3", "ap-south-1", "ap-southeast-1", "ap-southeast-2",
    "ca-central-1", "eu-central-1", "eu-north-1", "eu-west-1", "eu-west-2", "eu-west-3", "sa-east-1",
    "us-east-1", "us-east-2", "us-west-1", "us-west-2",
}  # fmt: skip
# The auth templates' default AllowedBedrockRegions (29 Regions).
TEMPLATE_DEFAULT_REGIONS = (
    "af-south-1,ap-east-2,ap-northeast-1,ap-northeast-2,ap-northeast-3,ap-south-1,ap-south-2,ap-southeast-1,"
    "ap-southeast-2,ap-southeast-3,ap-southeast-4,ca-central-1,ca-west-1,eu-central-1,eu-central-2,eu-north-1,"
    "eu-south-1,eu-south-2,eu-west-1,eu-west-2,eu-west-3,il-central-1,me-central-1,me-south-1,sa-east-1,us-east-1,"
    "us-east-2,us-west-1,us-west-2"
).split(",")
FAKE_KEY = "fake-key-material-for-tests"  # must never appear in the output
CONTROL_KEYS = ["identity", "allowed-model", "denied-model", "denied-region", "quota", "credential-cache"]


@pytest.fixture
def validate():
    """The command module, imported here so that each test fails on its own where the command does not exist."""
    return importlib.import_module("governed_inference_platform.cli.commands.validate")


# ---- fakes -------------------------------------------------------------------------------------------------------
def id_token(claims):
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJub25lIn0.{payload}.sig"


BANNER = "=" * 60


def blocked_banner(message):
    """What credential-process prints to stderr when it refuses credentials (main.go printQuotaBlocked)."""
    return (
        f"\n{BANNER}\nACCESS BLOCKED - QUOTA EXCEEDED\n{BANNER}\n\n{message}\n\n"
        f"To request an unblock, contact your administrator.\n{BANNER}\n"
    )


def go_quota_check(quota_api):
    """What credential-process makes of the quota API's answer: (allowed, message), as quota.Check does in
    source/go/internal/quota/quota.go, with the default fail mode (closed)."""
    try:
        status, body = quota_api.answer()
    except OSError as error:
        return False, f"Could not connect to quota service: {error}"
    if status == 200:
        try:
            data = json.loads(body)
        except ValueError:
            return False, "Could not parse quota response"
        return bool(data.get("allowed")), str(data.get("message") or "")
    if status == 401:
        return False, "Quota check authentication failed - invalid or expired token"
    return False, f"Quota check failed with status {status}"


class FakeCredentialProcess:
    """Stands in for the packaged credential-process: answers per flag and records every call.

    Credentials follow main.go run(): cached credentials are served as they are (the periodic quota re-check is
    not modelled, so a cached run never re-checks); without a cache, the quota API is asked first when the
    package has an endpoint, and a refusal prints the ACCESS BLOCKED banner and exits 1. `--clear-cache` empties
    the cache. `enforces_quota=False` stands for a credential-process that issues credentials although the API
    says blocked.
    """

    def __init__(
        self,
        *,
        creds_rc=0,
        creds_stderr="",
        token_claims=None,
        token_rc=0,
        clear_rc=0,
        clear_stderr="Cleared cached credentials for profile 'pilot'\n",
        cached=True,
        enforces_quota=True,
    ):
        self.creds_rc, self.creds_stderr = creds_rc, creds_stderr
        self.token_claims = {"email": EMAIL, "sub": "user-sub-1"} if token_claims is None else token_claims
        self.token_rc, self.clear_rc, self.clear_stderr = token_rc, clear_rc, clear_stderr
        self.cached, self.enforces_quota = cached, enforces_quota
        self.quota_api = None  # set by world.install when the package has a quota API endpoint
        self.calls = []

    def __call__(self, validate, argv, cwd, timeout):
        self.calls.append(list(argv[1:]))
        if "--clear-cache" in argv:
            if self.clear_rc == 0:
                self.cached = False
            return validate.RunResult(self.clear_rc, "", self.clear_stderr)
        if "--get-monitoring-token" in argv:
            return validate.RunResult(
                self.token_rc, id_token(self.token_claims) + "\n" if self.token_rc == 0 else "", ""
            )
        if self.creds_rc != 0:
            return validate.RunResult(self.creds_rc, "", self.creds_stderr)
        if not self.cached:
            if self.quota_api is not None and self.enforces_quota:
                allowed, message = go_quota_check(self.quota_api)
                if not allowed:
                    return validate.RunResult(1, "", blocked_banner(message))
            self.cached = True
        creds = {"Version": 1, "AccessKeyId": "ASIAFAKE", "SecretAccessKey": FAKE_KEY, "SessionToken": FAKE_KEY}
        return validate.RunResult(0, json.dumps(creds), "")


def access_denied(resource, by="because no identity-based policy allows the bedrock:InvokeModel action"):
    message = f"User: {SESSION_ARN} is not authorized to perform: bedrock:InvokeModel on resource: {resource} {by}"
    return ClientError({"Error": {"Code": "AccessDeniedException", "Message": message}}, "Converse")


def throttled():
    return ClientError({"Error": {"Code": "ThrottlingException", "Message": "Too many requests"}}, "Converse")


PROBE_KEY = "probe-key-material-for-tests"  # what the binding probe's STS answer carries; never shown


def token_payload(token):
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


class FakeAws:
    """Fake AWS clients. Only STS and the Bedrock runtime exist: any other service fails the test.

    `trust` is the binding of the role's trust policy as the auth templates write it: with "email" or "sub", STS
    accepts AssumeRoleWithWebIdentity only when RoleSessionName equals that claim of the token (`sts:RoleSessionName`
    condition); with "none", any name. `assume_error(session_name)` can return an error STS raises instead.
    """

    def __init__(self, arn=SESSION_ARN, outcome=None, trust="email", assume_error=None):
        self.arn = arn
        self.outcome = outcome or self.as_deployed
        self.trust, self.assume_error = trust, assume_error
        self.converse_calls = []
        self.assume_calls = []
        self.clients = []

    @staticmethod
    def as_deployed(region, model_id):
        """The sample's policy as deployed in an account that enabled no opt-in Region: there, the credentials are
        not valid (a non-IAM error). Elsewhere the allowed model in an allowed Region works, all else is denied."""
        if region not in DEFAULT_ENABLED and not region.startswith("us-gov-"):
            message = "The security token included in the request is invalid."
            return ClientError({"Error": {"Code": "UnrecognizedClientException", "Message": message}}, "Converse")
        if model_id.startswith("amazon."):
            return access_denied(f"arn:aws:bedrock:{region}::foundation-model/{model_id}")
        if region not in US_REGIONS:
            return access_denied(f"arn:aws:bedrock:{region}:{ACCOUNT}:inference-profile/{model_id}")
        return None

    def __call__(self, service, region, credentials):
        assert service in ("sts", "bedrock-runtime"), f"unexpected AWS client: {service}"
        if credentials is None:  # an unsigned client: AssumeRoleWithWebIdentity needs no AWS credentials
            assert service == "sts"
            self.clients.append(("sts-unsigned", region))
            return SimpleNamespace(assume_role_with_web_identity=self._assume)
        assert credentials["aws_secret_access_key"] == FAKE_KEY
        self.clients.append((service, region))
        if service == "sts":
            return SimpleNamespace(get_caller_identity=lambda: {"Arn": self.arn, "Account": ACCOUNT, "UserId": "AROA"})
        return SimpleNamespace(converse=lambda **kwargs: self._converse(region, kwargs))

    def _converse(self, region, kwargs):
        self.converse_calls.append((region, kwargs))
        outcome = self.outcome(region, kwargs["modelId"])
        if isinstance(outcome, Exception):
            raise outcome
        return {"output": {"message": {"role": "assistant", "content": [{"text": "H"}]}}, "stopReason": "max_tokens"}

    def call_for(self, predicate):
        return [c for c in self.converse_calls if predicate(*c)]

    def _assume(self, **kwargs):
        self.assume_calls.append(kwargs)
        error = self.assume_error(kwargs["RoleSessionName"]) if self.assume_error else None
        if error:
            raise error
        claims = token_payload(kwargs["WebIdentityToken"])
        if self.trust in ("email", "sub") and kwargs["RoleSessionName"] != claims.get(self.trust):
            message = "Not authorized to perform sts:AssumeRoleWithWebIdentity"
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": message}}, "AssumeRoleWithWebIdentity")
        session = f"arn:aws:sts::{ACCOUNT}:assumed-role/{ROLE}/{kwargs['RoleSessionName']}"
        creds = {"AccessKeyId": "ASIAPROBE", "SecretAccessKey": PROBE_KEY, "SessionToken": PROBE_KEY}
        return {"Credentials": creds, "AssumedRoleUser": {"Arn": session, "AssumedRoleId": "AROA:probe"}}


def quota_body(reason, *, mode="block", message=None):
    """A /check answer, built as deployment/infrastructure/lambda-functions/quota_check/index.py builds it."""
    usage = {"monthly_tokens": 2000, "monthly_limit": 1000, "monthly_percent": 200.0}
    policy = {"type": "user", "identifier": EMAIL}
    if reason == "no_policy":
        return {
            "allowed": True,
            "reason": "no_policy",
            "enforcement_mode": None,
            "usage": None,
            "policy": None,
            "unblock_status": None,
            "message": "No quota policy configured - unlimited access",
        }
    if reason == "missing_identity":  # MISSING_EMAIL_ENFORCEMENT=block (the default); no enforcement_mode key
        return {
            "error": "No user identity found (no JWT email claim or IAM session name)",
            "allowed": False,
            "reason": "missing_identity",
            "message": "Could not resolve user identity - access denied for security",
        }
    if reason == "check_failed":  # ERROR_HANDLING_MODE=fail_closed (the default)
        return {
            "allowed": False,
            "reason": "check_failed",
            "enforcement_mode": None,
            "usage": None,
            "policy": None,
            "unblock_status": None,
            "message": "Quota check failed (fail_closed)",
        }
    if reason == "unblocked":
        return {
            "allowed": True,
            "reason": "unblocked",
            "enforcement_mode": mode,
            "usage": usage,
            "policy": policy,
            "unblock_status": {"is_unblocked": True, "expires_at": "2026-12-11T12:00:00+00:00"},
            "message": "Access granted - temporarily unblocked until 2026-12-11T12:00:00+00:00",
        }
    if reason == "within_quota":
        return {
            "allowed": True,
            "reason": "within_quota",
            "enforcement_mode": mode,
            "usage": usage,
            "policy": policy,
            "unblock_status": {"is_unblocked": False},
            "message": "Access granted - within quota limits",
        }
    messages = {
        "monthly_exceeded": "Monthly quota exceeded: 2,000 / 1,000 tokens (200.0%). Contact your administrator "
        "for assistance.",
        "daily_exceeded": "Daily quota exceeded: 2,000 / 1,000 tokens (200.0%). Quota resets at UTC midnight.",
        "monthly_cost_exceeded": "Monthly spend limit exceeded: $2.00 / $1.00 (200.0%). Contact your administrator.",
        "daily_cost_exceeded": "Daily spend limit exceeded: $2.00 / $1.00. Resets at UTC midnight.",
    }
    return {
        "allowed": False,
        "reason": reason,
        "enforcement_mode": mode,
        "usage": usage,
        "policy": policy,
        "unblock_status": {"is_unblocked": False},
        "message": message or messages[reason],
    }


class FakeQuotaApi:
    """The quota API's GET /check. Every answer is HTTP 200 with a body from quota_body() unless set otherwise;
    the API Gateway JWT authorizer answers 401 before the function runs."""

    def __init__(self, status=200, body=None, error=None):
        self.status = status
        self.body = quota_body("within_quota") if body is None else body
        self.error = error
        self.calls = []

    def answer(self):
        if self.error:
            raise self.error
        return self.status, self.body if isinstance(self.body, str) else json.dumps(self.body)

    def __call__(self, url, bearer, timeout):
        self.calls.append((url, bearer))
        return self.answer()


# ---- fixtures ----------------------------------------------------------------------------------------------------
def make_profile(**overrides):
    values = {
        "name": "pilot",
        "provider_domain": "pilot.auth.us-east-1.amazoncognito.com",
        "client_id": "client-1",
        "credential_storage": "session",
        "aws_region": "us-east-1",
        "identity_pool_name": "pilot",
        "provider_type": "cognito",
        "federation_type": "direct",
        "federated_role_arn": ROLE_ARN,
        "session_name_binding": "email",
        "allowed_bedrock_regions": list(US_REGIONS),
        "selected_model": ALLOWED_MODEL,
        "selected_source_region": "us-east-1",
    }
    values.update(overrides)
    return Profile(**values)


@pytest.fixture
def world(tmp_path, monkeypatch, validate):
    """A saved profile, a built package for it, and the three fakes wired into the command."""
    state = SimpleNamespace(
        cp=FakeCredentialProcess(), aws=FakeAws(), quota=FakeQuotaApi(), dist=tmp_path / "dist", tmp=tmp_path
    )

    def install(profile=None, package_config=None, binary=True):
        profile = profile or make_profile()
        Config().save_profile(profile)
        package = state.dist / profile.name / "2026-12-10-120000"
        package.mkdir(parents=True)
        (package / "install.sh").write_text("#!/bin/sh\n", encoding="utf-8")
        entry = {
            "aws_region": profile.aws_region,
            "provider_type": profile.provider_type,
            "federation_type": profile.federation_type,
            "federated_role_arn": profile.federated_role_arn,
        }
        if profile.session_name_binding != "none":
            entry["session_name_binding"] = profile.session_name_binding
        entry.update(package_config or {})
        (package / "config.json").write_text(json.dumps({"profiles": {profile.name: entry}}), encoding="utf-8")
        if binary:
            for suffix in ("macos-arm64", "macos-intel", "linux-x64", "linux-arm64", "windows.exe"):
                (package / f"credential-process-{suffix}").write_text("", encoding="utf-8")
        state.cp.quota_api = state.quota if entry.get("quota_api_endpoint") else None
        state.package = package
        return package

    state.install = install
    monkeypatch.setattr(validate.ValidateCommand, "runner", staticmethod(lambda *a, **k: state.cp(validate, *a, **k)))
    monkeypatch.setattr(validate.ValidateCommand, "client_factory", staticmethod(lambda *a: state.aws(*a)))
    monkeypatch.setattr(validate.ValidateCommand, "http_get", staticmethod(lambda *a: state.quota(*a)))
    monkeypatch.setattr(validate.ValidateCommand, "package_dirs", staticmethod(lambda: [state.dist]))
    return state


def run(args="", json_output=True):
    tester = ApplicationTester(create_application())
    code = tester.execute(f"validate --profile pilot {args}{' --json' if json_output else ''}".strip())
    out = tester.io.fetch_output()
    err = tester.io.fetch_error()
    data = json.loads(out) if json_output else None
    return SimpleNamespace(code=code, out=out, err=err, data=data)


def controls(result):
    return {c["control"]: c for c in result.data["controls"]}


def status_of(result):
    return {k: c["status"] for k, c in controls(result).items()}


# ---- registration, options and the gip test pin -----------------------------------------------------------------
def test_validate_is_registered_with_its_options():
    command = create_application().find("validate")
    options = {o.name: o for o in command.definition.options}
    assert {"profile", "quota", "clear-cache", "json"} <= set(options)
    assert options["quota"].is_flag() and options["clear-cache"].is_flag() and options["json"].is_flag()
    assert options["profile"].shortcut == "p"


# What the command says about its live testing (LIVE_VALIDATION.md, LV-20). It is printed for every profile, so it
# names the one configuration that was run and where the list is, and it claims nothing for any other.
LIVE_RUN = (
    "run live in one configuration (generic OIDC sign-in, Direct STS, SessionNameBinding=email): LV-20 in "
    "assets/docs/LIVE_VALIDATION.md lists what that run covered; other configurations are not live-tested"
)


def test_validate_help_names_every_control_and_the_exit_codes():
    tester = ApplicationTester(create_application())
    assert tester.execute("validate --help") == 0
    out = tester.io.fetch_output()
    for word in ("--quota", "--clear-cache", "--json", "Exit codes"):
        assert word in out
    assert f"The command was {LIVE_RUN}." in " ".join(out.split())
    assert "built and unit-tested, not live-tested" not in out


def test_gip_test_options_are_unchanged():
    """The options of `gip test`, which this release leaves unchanged."""
    command = create_application().find("test")
    from governed_inference_platform.cli.commands.test import TestCommand

    assert isinstance(command, TestCommand)
    assert TestCommand.description == "Test authentication and verify access to Bedrock"
    assert [(o.name, o.shortcut, o.is_flag(), o.default, o.description) for o in TestCommand.options] == [
        ("profile", "p", False, None, "Profile name to test (defaults to active profile)"),
        ("full", None, True, False, "Test all allowed regions (default: tests 3 representative regions)"),
        ("quota-only", None, True, False, "Run only quota monitoring tests (API, policies, usage capture)"),
        ("quota-api", None, False, None, "Test quota API with optional custom endpoint override"),
    ]


def test_gip_test_still_exits_1_without_a_profile():
    """`gip test`'s first exit path, untouched by the new command."""
    tester = ApplicationTester(create_application())
    assert tester.execute("test --profile does-not-exist") == 1


# ---- all controls on the default path: Direct STS, email binding -------------------------------------------------
def test_all_controls_pass_on_the_deployed_policy_and_exit_0(world):
    world.install()
    result = run()
    assert result.code == 0, result.out
    assert status_of(result) == {
        "identity": "PASS",
        "allowed-model": "PASS",
        "denied-model": "PASS",
        "denied-region": "PASS",
        "quota": "SKIP",
        "credential-cache": "SKIP",
    }
    assert [c["control"] for c in result.data["controls"]] == CONTROL_KEYS
    assert result.data["exit_code"] == 0
    assert result.data["summary"] == {"passed": 4, "failed": 0, "skipped": 2, "undecided": 0}


def test_requests_are_the_smallest_possible(world):
    world.install()
    run()
    assert world.aws.converse_calls, "no model call was made"
    for _region, kwargs in world.aws.converse_calls:
        assert kwargs["inferenceConfig"] == {"maxTokens": 1}
        assert len(kwargs["messages"]) == 1


def test_credentials_never_reach_the_output(world):
    world.install()
    for args, as_json in (("--quota --clear-cache", True), ("", False)):
        result = run(args, json_output=as_json)
        assert FAKE_KEY not in result.out + result.err
        assert "eyJhbGciOiJub25lIn0" not in result.out + result.err  # the ID token


# ---- identity ----------------------------------------------------------------------------------------------------
def test_identity_pass_names_the_trust_policy_binding(world):
    world.install()
    identity = controls(run())["identity"]
    assert identity["status"] == "PASS"
    assert EMAIL in identity["detail"]
    assert "trust policy" in identity["enforced_by"] and "SessionNameBinding=email" in identity["enforced_by"]


def test_identity_without_binding_is_never_pass(world):
    """With SessionNameBinding=none, credential-process chooses the name, so a name equal to the email shows
    naming, not binding."""
    world.install(make_profile(session_name_binding="none"))
    identity = controls(run())["identity"]
    assert identity["status"] == "SKIP"
    assert f"is the email claim {EMAIL}, but nothing enforces it" in identity["detail"]
    assert "SessionNameBinding=none" in identity["enforced_by"]
    assert "does not require" in identity["enforced_by"]
    assert "or gip-<sub> when the token has none" in identity["enforced_by"]
    assert world.aws.assume_calls == []


@pytest.mark.parametrize(
    "claims, session",
    [
        ({"sub": "user-sub-1"}, "gip-user-sub-1"),  # no email claim: credential-process names the session from sub
        ({"email": "o'brien@example.com", "sub": "user-sub-1"}, "o-brien@example.com"),  # a sanitized email
        ({"email": "a" * 70 + "@example.com", "sub": "user-sub-1"}, "a" * 64),  # an email cut to 64 characters
    ],
    ids=["no-email-claim", "sanitized-email", "shortened-email"],
)
def test_identity_without_binding_is_skip_whatever_name_credential_process_chose(world, claims, session):
    """With SessionNameBinding=none nothing binds the name, and credential-process does not always use the email
    claim as it is (legacySessionName in source/go/internal/federation/sts.go). Such a name is no failure."""
    world.cp = FakeCredentialProcess(token_claims=claims)
    world.aws = FakeAws(arn=f"arn:aws:sts::{ACCOUNT}:assumed-role/{ROLE}/{session}")
    world.install(make_profile(session_name_binding="none"))
    result = run()
    identity = controls(result)["identity"]
    assert identity["status"] == "SKIP", identity
    assert f"the session name of {ROLE} is {session}, but nothing enforces it" in identity["detail"]
    assert "claim" not in identity["detail"]
    assert result.code == 0
    assert world.aws.assume_calls == []


@pytest.mark.parametrize("binding", ["email", "sub"])
def test_identity_with_a_binding_still_fails_on_a_name_that_is_not_the_claim(world, binding):
    """The bound cases keep their order: the claim is compared before anything else is decided."""
    world.aws = FakeAws(arn=f"arn:aws:sts::{ACCOUNT}:assumed-role/{ROLE}/someone-else", trust=binding)
    world.install(make_profile(session_name_binding=binding))
    result = run()
    identity = controls(result)["identity"]
    assert identity["status"] == "FAIL" and "someone-else" in identity["detail"]
    assert result.code == 1


def test_identity_binding_is_probed_and_pass_only_when_sts_refuses_another_name(world):
    world.install()
    result = run()
    identity = controls(result)["identity"]
    assert identity["status"] == "PASS"
    assert "refused" in identity["detail"] and "gip-validate-probe" in identity["detail"]
    names = [call["RoleSessionName"] for call in world.aws.assume_calls]
    assert names == [EMAIL, "gip-validate-probe"]  # the claim first (accepted), then another name
    for call in world.aws.assume_calls:
        assert call["RoleArn"] == ROLE_ARN and call["DurationSeconds"] == 900
        assert token_payload(call["WebIdentityToken"])["email"] == EMAIL
    assert ("sts-unsigned", "us-east-1") in world.aws.clients


def test_identity_binding_not_enforced_by_sts_is_a_failure(world):
    world.aws = FakeAws(trust="none")
    world.install()
    for as_json in (True, False):
        result = run(json_output=as_json)
        assert PROBE_KEY not in result.out + result.err
    identity = controls(run())["identity"]
    assert identity["status"] == "FAIL"
    assert "accepted" in identity["detail"] and "discarded" in identity["detail"]
    assert run().code == 1


@pytest.mark.parametrize(
    ("refuse", "word"),
    [
        (lambda name: ClientError({"Error": {"Code": "ExpiredTokenException", "Message": "Token expired"}}, "x"),
         "claim"),
        (lambda name: None if name == EMAIL else ClientError(
            {"Error": {"Code": "ValidationError", "Message": "role_session_name claim differs"}}, "x"), "ValidationError"),
        (lambda name: None if name == EMAIL else EndpointConnectionError(endpoint_url="https://sts.us-east-1.amazonaws.com"),
         "EndpointConnectionError"),
    ],
)  # fmt: skip
def test_identity_binding_probe_that_cannot_decide_is_undecided(world, refuse, word):
    world.aws = FakeAws(assume_error=refuse)
    world.install()
    identity = controls(run())["identity"]
    assert identity["status"] == "ERROR" and word in identity["detail"]


@pytest.mark.parametrize("binding", ["email", "sub", "none"])
def test_identity_without_a_readable_id_token_is_undecided(world, binding):
    """No ID token, no claim to compare: never PASS, and with SessionNameBinding=none not SKIP either."""
    world.cp = FakeCredentialProcess(token_rc=1)
    world.install(make_profile(session_name_binding=binding))
    identity = controls(run())["identity"]
    assert identity["status"] == "ERROR" and "ID token" in identity["detail"]
    assert world.aws.assume_calls == []


def test_identity_fails_when_the_session_name_is_not_the_email(world):
    world.aws = FakeAws(arn=f"arn:aws:sts::{ACCOUNT}:assumed-role/{ROLE}/someone-else")
    world.install()
    result = run()
    identity = controls(result)["identity"]
    assert identity["status"] == "FAIL"
    assert "someone-else" in identity["detail"] and EMAIL in identity["detail"]
    assert result.code == 1


def test_identity_fails_when_the_token_has_no_email_claim(world):
    world.cp = FakeCredentialProcess(token_claims={"sub": "user-sub-1"})
    world.install()
    assert controls(run())["identity"]["status"] == "FAIL"


@pytest.mark.parametrize("binding", ["email", "sub", "none"])
def test_identity_fails_when_the_role_is_not_the_profiles_role(world, binding):
    """Whatever the binding: with SessionNameBinding=none the line is SKIP only on the profile's role."""
    world.aws = FakeAws(arn=f"arn:aws:sts::{ACCOUNT}:assumed-role/SomeOtherRole/{EMAIL}")
    world.install(make_profile(session_name_binding=binding))
    result = run()
    identity = controls(result)["identity"]
    assert identity["status"] == "FAIL"
    assert "SomeOtherRole" in identity["detail"]
    assert result.code == 1


@pytest.mark.parametrize("binding", ["email", "sub", "none"])
def test_identity_fails_for_the_same_role_name_in_another_account(world, binding):
    """The account half of the role check, whatever the binding."""
    world.aws = FakeAws(arn=f"arn:aws:sts::999999999999:assumed-role/{ROLE}/{EMAIL}")
    world.install(make_profile(session_name_binding=binding))
    identity = controls(run())["identity"]
    assert identity["status"] == "FAIL"
    assert "999999999999" in identity["detail"] and ACCOUNT in identity["detail"]


def test_identity_compares_with_the_profile_not_the_package(world):
    """A package for another role must not make that role the expectation."""
    other = "arn:aws:iam::999999999999:role/OtherRole"
    world.aws = FakeAws(arn=f"arn:aws:sts::999999999999:assumed-role/OtherRole/{EMAIL}")
    world.install(package_config={"federated_role_arn": other})
    result = run()
    assert set(status_of(result).values()) == {"ERROR"}
    for control in result.data["controls"]:
        assert "not built from this profile" in control["detail"] and "gip package" in control["detail"]
    assert world.cp.calls == [] and world.aws.clients == []
    assert result.code == 2


@pytest.mark.parametrize(
    "package_config",
    [{"federation_type": "cognito"}, {"session_name_binding": "sub"}],
    ids=["federation-type", "session-name-binding"],
)
def test_a_package_that_does_not_match_the_profile_stops_the_run(world, package_config):
    world.install(package_config=package_config)
    result = run("--quota --clear-cache")
    assert set(status_of(result).values()) == {"ERROR"}
    assert next(iter(package_config)) in controls(result)["identity"]["detail"]
    assert world.cp.calls == []


def test_identity_without_a_role_in_the_profile_is_undecided(world):
    world.install(make_profile(federated_role_arn=None), package_config={"federated_role_arn": ROLE_ARN})
    identity = controls(run())["identity"]
    assert identity["status"] == "ERROR" and "federated_role_arn" in identity["detail"]


@pytest.mark.parametrize(
    "arn",
    [
        f"arn:aws:iam::{ACCOUNT}:user/x:assumed-role/{ROLE}/{EMAIL}",  # an IAM user path that embeds a session ARN
        f"prefix-{SESSION_ARN}",
        f"{SESSION_ARN}/extra",
        f"{SESSION_ARN}\n",
    ],
)
def test_identity_matches_the_whole_arn_not_a_marker_inside_it(world, arn):
    world.aws = FakeAws(arn=arn)
    world.install()
    assert controls(run())["identity"]["status"] == "FAIL"


def test_identity_skips_on_cognito_identity_pool_federation(world):
    profile = make_profile(federation_type="cognito", federated_role_arn=None, session_name_binding="none")
    world.install(profile, package_config={"identity_pool_id": "us-east-1:pool"})
    result = run()
    identity = controls(result)["identity"]
    assert identity["status"] == "SKIP"
    assert "Cognito Identity Pool" in identity["detail"]
    assert controls(result)["allowed-model"]["status"] == "PASS"


MODEL_LINES = ("allowed-model", "denied-model", "denied-region")
COGNITO_SESSION = f"arn:aws:sts::{ACCOUNT}:assumed-role/OtherPoolRole/CognitoIdentityCredentials"


def test_on_cognito_identity_pool_federation_the_model_lines_name_the_role_they_ran_on(world):
    """With Cognito Identity Pool federation the profile records no pool or role to compare the package with, so a
    package from another deployment would be checked on that deployment's role. The three model lines stay PASS
    and say which role the calls ran on (from sts:GetCallerIdentity) and that it was not compared."""
    world.aws = FakeAws(arn=COGNITO_SESSION)
    profile = make_profile(federation_type="cognito", federated_role_arn=None, session_name_binding="none")
    world.install(profile, package_config={"identity_pool_id": "us-east-1:pool"})
    for as_json in (True, False):
        result = run(json_output=as_json)
        assert result.code == 0
        if as_json:
            for key in MODEL_LINES:
                line = controls(result)[key]
                assert line["status"] == "PASS", key
                assert "role OtherPoolRole in account 123456789012" in line["detail"], key
                assert "sts:GetCallerIdentity" in line["detail"], key
                assert "not compared with the profile" in line["detail"], key
        else:
            names = ("PASS  Allowed model:", "PASS  Denied model:", "PASS  Denied Region:")
            model_lines = [ln for ln in result.out.splitlines() if ln.startswith(names)]
            assert len(model_lines) == 3 and all("role OtherPoolRole" in ln for ln in model_lines), result.out


def test_on_cognito_federation_a_role_that_cannot_be_read_is_said_so(world):
    class NoCallerIdentity(FakeAws):
        def __call__(self, service, region, credentials):
            client = super().__call__(service, region, credentials)
            if service == "sts" and credentials is not None:

                def refuse():
                    raise EndpointConnectionError(endpoint_url="https://sts.us-east-1.amazonaws.com")

                client.get_caller_identity = refuse
            return client

    world.aws = NoCallerIdentity()
    profile = make_profile(federation_type="cognito", federated_role_arn=None, session_name_binding="none")
    world.install(profile, package_config={"identity_pool_id": "us-east-1:pool"})
    result = run()
    for key in MODEL_LINES:
        detail = controls(result)[key]["detail"]
        assert "role is not known" in detail and "EndpointConnectionError" in detail, key


def test_on_direct_federation_the_model_lines_do_not_repeat_the_role(world):
    """On direct federation the Identity line compares the role with the profile, so the model lines stay as they
    were."""
    world.install()
    result = run()
    for key in MODEL_LINES:
        assert "not compared with the profile" not in controls(result)[key]["detail"], key


def test_identity_bound_to_sub_is_probed(world):
    world.aws = FakeAws(arn=f"arn:aws:sts::{ACCOUNT}:assumed-role/{ROLE}/user-sub-1", trust="sub")
    world.install(make_profile(session_name_binding="sub"))
    identity = controls(run())["identity"]
    assert identity["status"] == "PASS"
    assert "sub claim user-sub-1" in identity["detail"]
    assert [call["RoleSessionName"] for call in world.aws.assume_calls] == ["user-sub-1", "gip-validate-probe"]
    assert "SessionNameBinding=sub" in identity["enforced_by"]


def test_identity_bound_to_sub_with_another_session_name_fails(world):
    world.aws = FakeAws(arn=f"arn:aws:sts::{ACCOUNT}:assumed-role/{ROLE}/{EMAIL}", trust="sub")
    world.install(make_profile(session_name_binding="sub"))
    assert controls(run())["identity"]["status"] == "FAIL"


def test_no_credentials_is_undecided_for_every_control_that_needs_them(world):
    world.cp = FakeCredentialProcess(creds_rc=1, creds_stderr="Error: sign-in failed\n")
    world.install()
    result = run()
    statuses = status_of(result)
    assert statuses["identity"] == statuses["allowed-model"] == "ERROR"
    assert statuses["denied-model"] == statuses["denied-region"] == "ERROR"
    assert "sign-in failed" in controls(result)["identity"]["detail"]
    assert result.code == 2
    assert world.aws.clients == []


NEEDS_CREDENTIALS = ("identity", "allowed-model", "denied-model", "denied-region")


def test_a_quota_block_at_sign_in_is_seen_on_the_quota_line_and_skips_the_rest(world):
    """Without --quota: credential-process's ACCESS BLOCKED refusal, carrying the API's exceeded message, is a block
    seen in this run. The controls that need credentials are SKIP with that reason, not undecided."""
    world.quota = FakeQuotaApi(body=quota_body("monthly_exceeded"))
    world.cp = FakeCredentialProcess(cached=False)
    world.install(package_config={"quota_api_endpoint": QUOTA_URL})
    result = run()
    quota = controls(result)["quota"]
    assert quota["status"] == "PASS"
    assert "ACCESS BLOCKED" in quota["detail"] and "Monthly quota exceeded" in quota["detail"]
    for key in NEEDS_CREDENTIALS:
        assert controls(result)[key]["status"] == "SKIP", key
        assert "blocked by quota" in controls(result)[key]["detail"], key
    assert world.quota.calls == []  # the command itself did not ask the API
    assert result.code == 0


# ---- allowed model -----------------------------------------------------------------------------------------------
def test_allowed_model_uses_the_profiles_model_and_source_region(world):
    world.install()
    run()
    assert world.aws.call_for(lambda region, kw: kw["modelId"] == ALLOWED_MODEL and region == "us-east-1")


def test_allowed_model_line_names_the_model_it_called_and_help_says_the_tier_models_are_not(world):
    """The line calls selected_model, which can differ from the models the client settings pin per tier; the
    detail names the model and --help says the tier models are not called, so a reader does not assume them."""
    world.install()
    allowed = controls(run())["allowed-model"]
    assert allowed["status"] == "PASS" and allowed["detail"] == f"{ALLOWED_MODEL} answered in us-east-1"
    tester = ApplicationTester(create_application())
    tester.execute("validate --help")
    assert "the models the client settings pin per tier are not called" in " ".join(tester.io.fetch_output().split())


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (access_denied(f"arn:aws:bedrock:us-east-1:{ACCOUNT}:inference-profile/{ALLOWED_MODEL}"), "FAIL", 1),
        (throttled(), "ERROR", 2),
        (EndpointConnectionError(endpoint_url="https://bedrock-runtime.us-east-1.amazonaws.com"), "ERROR", 2),
    ],
)
def test_allowed_model_fails_on_a_denial_and_is_undecided_on_throttling_or_network(world, error, status, code):
    def outcome(region, model_id):
        return error if model_id == ALLOWED_MODEL else FakeAws.as_deployed(region, model_id)

    world.aws = FakeAws(outcome=outcome)
    world.install()
    result = run()
    assert controls(result)["allowed-model"]["status"] == status
    assert result.code == code


def test_allowed_model_without_a_model_in_the_profile_is_undecided(world):
    world.install(make_profile(selected_model=None))
    result = run()
    assert controls(result)["allowed-model"]["status"] == "ERROR"
    assert "gip init" in controls(result)["allowed-model"]["detail"]


# ---- denied model ------------------------------------------------------------------------------------------------
def test_denied_model_is_the_amazon_nova_model_in_an_allowed_region(world):
    world.install()
    result = run()
    calls = world.aws.call_for(lambda region, kw: kw["modelId"].startswith("amazon."))
    assert [(region, kw["modelId"]) for region, kw in calls] == [("us-east-1", "amazon.nova-pro-v1:0")]
    denied = controls(result)["denied-model"]
    assert denied["status"] == "PASS"
    assert "AccessDeniedException" in denied["detail"]
    assert "RestrictToAnthropicModels" in denied["enforced_by"]


def test_denied_model_unexpected_success_is_a_failure(world):
    def outcome(region, model_id):
        return None if model_id.startswith("amazon.") else FakeAws.as_deployed(region, model_id)

    world.aws = FakeAws(outcome=outcome)
    world.install()
    result = run()
    denied = controls(result)["denied-model"]
    assert denied["status"] == "FAIL"
    assert "succeeded" in denied["detail"]
    assert result.code == 1


def test_denied_model_throttled_is_undecided(world):
    def outcome(region, model_id):
        return throttled() if model_id.startswith("amazon.") else FakeAws.as_deployed(region, model_id)

    world.aws = FakeAws(outcome=outcome)
    world.install()
    result = run()
    assert controls(result)["denied-model"]["status"] == "ERROR"
    assert result.code == 2


def test_denied_model_skips_when_the_profile_allows_every_model(world):
    world.install(make_profile(restrict_to_anthropic_models=False))
    result = run()
    denied = controls(result)["denied-model"]
    assert denied["status"] == "SKIP"
    assert "restrict_to_anthropic_models" in denied["detail"]
    assert not world.aws.call_for(lambda region, kw: kw["modelId"].startswith("amazon."))


def _denied_model_enforced_by_on_each_path(world, profile_overrides):
    """The Denied model line's "Enforced by" text with credentials, without them (ERROR), when blocked by quota
    (SKIP) and when the package does not match the profile (ERROR), for one profile."""
    seen = {}
    paths = {
        "credentials": (FakeCredentialProcess(), FakeQuotaApi(), {}, ""),
        "no-credentials": (FakeCredentialProcess(creds_rc=1, creds_stderr="Error: sign-in failed\n"), FakeQuotaApi(), {}, ""),
        "blocked": (FakeCredentialProcess(cached=False), FakeQuotaApi(body=quota_body("monthly_exceeded")),
                    {"quota_api_endpoint": QUOTA_URL}, ""),
        "package-drift": (FakeCredentialProcess(), FakeQuotaApi(), {"session_name_binding": "sub"}, ""),
    }  # fmt: skip
    for name, (cp, quota, package_config, args) in paths.items():
        world.cp, world.quota, world.aws = cp, quota, FakeAws()
        shutil.rmtree(world.dist / "pilot", ignore_errors=True)  # one package per path
        world.install(make_profile(**profile_overrides), package_config=package_config)
        seen[name] = controls(run(args))["denied-model"]
    return seen


@pytest.mark.parametrize(
    ("overrides", "words"),
    [
        ({"allow_openai_models": True}, ("anthropic.* and openai.* models only", "AllowOpenAIModels=true")),
        ({}, ("anthropic.* models only", "RestrictToAnthropicModels=true")),
        ({"restrict_to_anthropic_models": False}, ("RestrictToAnthropicModels=false",)),
    ],
    ids=["openai-allowed", "anthropic-only", "every-model"],
)
def test_denied_model_names_the_same_enforcement_on_every_path(world, overrides, words):
    """For one profile the Denied model line names the same policy whether or not credentials were issued."""
    seen = _denied_model_enforced_by_on_each_path(world, overrides)
    assert {line["status"] for line in seen.values()} >= {"ERROR", "SKIP"}, seen
    texts = {name: line["enforced_by"] for name, line in seen.items()}
    assert len(set(texts.values())) == 1, texts
    for word in words:
        assert word in texts["no-credentials"], texts
    if "allow_openai_models" not in overrides:
        assert "openai" not in texts["no-credentials"], texts


def test_a_denial_that_names_no_policy_is_not_a_pass(world):
    def outcome(region, model_id):
        if model_id.startswith("amazon."):
            message = "You don't have access to the model with the specified model ID."
            return ClientError({"Error": {"Code": "AccessDeniedException", "Message": message}}, "Converse")
        return FakeAws.as_deployed(region, model_id)

    world.aws = FakeAws(outcome=outcome)
    world.install()
    assert controls(run())["denied-model"]["status"] == "ERROR"


def test_a_denial_by_a_service_control_policy_names_that_policy(world):
    def outcome(region, model_id):
        if model_id.startswith("amazon."):
            return access_denied(
                "arn:aws:bedrock:us-east-1::foundation-model/x", by="with an explicit deny in a service control policy"
            )
        return FakeAws.as_deployed(region, model_id)

    world.aws = FakeAws(outcome=outcome)
    world.install()
    denied = controls(run())["denied-model"]
    assert denied["status"] == "PASS"
    assert "service control policy" in denied["enforced_by"]


# ---- denied Region -----------------------------------------------------------------------------------------------
def test_denied_region_calls_a_claude_profile_in_a_region_outside_the_list(world, validate):
    world.install()
    result = run()
    region_control = controls(result)["denied-region"]
    assert region_control["status"] == "PASS"
    outside = world.aws.call_for(lambda region, kw: region not in US_REGIONS)
    assert len(outside) == 1
    region, kwargs = outside[0]
    from governed_inference_platform.models import CLAUDE_MODELS

    sources = {p.model_id: p.source_regions for m in CLAUDE_MODELS.values() for p in m.profiles.values()}
    assert ".anthropic." in kwargs["modelId"] and region in sources[kwargs["modelId"]]
    assert "aws:RequestedRegion" in region_control["enforced_by"]


def test_denied_region_unexpected_success_is_a_failure(world):
    world.aws = FakeAws(outcome=lambda region, model_id: None if not model_id.startswith("amazon.") else throttled())
    world.install()
    result = run()
    assert controls(result)["denied-region"]["status"] == "FAIL"
    assert result.code == 1


def test_denied_region_skips_when_the_list_has_every_region_with_a_claude_profile(world, validate):
    from governed_inference_platform.models import CLAUDE_MODELS

    every = sorted({r for m in CLAUDE_MODELS.values() for p in m.profiles.values() for r in p.source_regions})
    world.install(make_profile(allowed_bedrock_regions=every))
    result = run()
    region_control = controls(result)["denied-region"]
    assert region_control["status"] == "SKIP"
    assert "global" in region_control["detail"]


def test_pick_denied_region_stays_in_the_callers_partition(validate):
    region, model_id = validate.pick_denied_region({"us-gov-west-1"}, "aws-us-gov")
    assert region.startswith("us-gov-") and region != "us-gov-west-1"
    region, model_id = validate.pick_denied_region(set(US_REGIONS), "aws")
    assert not region.startswith(("us-gov-", "cn-")) and region not in US_REGIONS
    assert validate.pick_denied_region({"us-gov-west-1", "us-gov-east-1"}, "aws-us-gov") is None


def test_pick_denied_region_prefers_geographic_profiles_and_the_cheapest_model(validate):
    region, model_id = validate.pick_denied_region(set(US_REGIONS), "aws")
    assert not model_id.startswith("global.")
    assert "haiku" in model_id


@pytest.mark.parametrize("regions", [[], TEMPLATE_DEFAULT_REGIONS], ids=["empty-list", "template-default"])
def test_denied_region_never_calls_an_opt_in_region(world, regions):
    """An empty list (read as `gip deploy auth` reads it, every commercial catalog Region) and the templates'
    default list leave only opt-in Regions outside. Those are disabled by default, so the control is SKIP."""
    world.install(make_profile(allowed_bedrock_regions=regions))
    result = run()
    region_control = controls(result)["denied-region"]
    assert region_control["status"] == "SKIP"
    assert "enabled by default" in region_control["detail"]
    assert all(region in DEFAULT_ENABLED for region, _ in world.aws.converse_calls)
    assert result.code == 0


@pytest.mark.parametrize(
    "allowed",
    [set(US_REGIONS), {"eu-central-1", "eu-west-1", "eu-west-3", "eu-north-1", "eu-south-1", "eu-south-2"},
     {"ap-northeast-1", "ap-northeast-3"}, set(DEFAULT_ENABLED) - {"sa-east-1"}],
)  # fmt: skip
def test_pick_denied_region_picks_only_regions_enabled_by_default(validate, allowed):
    region, _model_id = validate.pick_denied_region(allowed, "aws")
    assert region in DEFAULT_ENABLED and region not in allowed


@pytest.mark.parametrize(
    ("key", "outcome", "words"),
    [
        ("allowed-model", lambda region, model_id: throttled(), (ALLOWED_MODEL, "us-east-1")),
        ("denied-model", lambda region, model_id: throttled() if model_id.startswith("amazon.") else None,
         ("amazon.nova-pro-v1:0", "us-east-1")),
        ("denied-region", lambda region, model_id: throttled() if region not in US_REGIONS else None,
         ("eu-west-1", ".anthropic.")),
    ],
)  # fmt: skip
def test_every_undecided_call_names_the_model_and_region_it_called(world, key, outcome, words):
    world.aws = FakeAws(outcome=outcome)
    world.install()
    control = controls(run())[key]
    assert control["status"] == "ERROR"
    for word in words:
        assert word in control["detail"], word


def test_denied_model_without_an_allowed_region_to_call_is_undecided(world):
    """No allowed Region in the caller's partition to send the denied model to: never PASS."""
    world.install(make_profile(allowed_bedrock_regions=["us-gov-west-1"], selected_source_region="us-east-1"))
    denied = controls(run())["denied-model"]
    assert denied["status"] == "ERROR"
    assert not world.aws.call_for(lambda region, kw: kw["modelId"].startswith("amazon."))


# ---- quota block (optional) --------------------------------------------------------------------------------------
QUOTA_URL = "https://quota.example.com/prod"


def test_quota_is_skipped_unless_asked(world):
    world.install(package_config={"quota_api_endpoint": QUOTA_URL})
    quota = controls(run())["quota"]
    assert quota["status"] == "SKIP" and "--quota" in quota["detail"]
    assert world.quota.calls == []


def test_quota_asks_the_api_with_the_id_token(world):
    world.install(package_config={"quota_api_endpoint": QUOTA_URL})
    run("--quota")
    url, bearer = world.quota.calls[0]
    assert url == QUOTA_URL + "/check"
    assert bearer.startswith("eyJ")


@pytest.mark.parametrize(
    ("body", "words"),
    [
        (quota_body("no_policy"), ("no quota policy applies", "nothing can block", "unlimited access")),
        (quota_body("within_quota", mode="alert"), ("monthly enforcement: alert", "never blocks", "daily mode")),
        (
            quota_body("within_quota", mode="block"),
            ("within quota", "monthly enforcement: block", "within quota limits"),
        ),
        (quota_body("unblocked"), ("unblocked", "temporarily unblocked until")),
    ],
)
def test_quota_is_skip_when_there_is_no_block_to_see(world, body, words):
    """An allowed answer is never PASS. The line says what the API answered and how to see a block."""
    world.quota = FakeQuotaApi(body=body)
    world.install(package_config={"quota_api_endpoint": QUOTA_URL})
    result = run("--quota")
    quota = controls(result)["quota"]
    assert quota["status"] == "SKIP"
    assert body["reason"] in quota["detail"]
    for word in words:
        assert word in quota["detail"], word
    assert "steps 5 and 6" in quota["detail"]
    assert result.code == 0


def test_quota_block_seen_after_the_cache_is_cleared_is_pass(world):
    """The post's step 6: the API answers blocked and credential-process, signing in again, issues nothing."""
    world.quota = FakeQuotaApi(body=quota_body("monthly_exceeded"))
    world.install(package_config={"quota_api_endpoint": QUOTA_URL})
    result = run("--quota --clear-cache", json_output=False)
    lines = {
        line.split(":")[0].split(None, 1)[1]: line
        for line in result.out.splitlines()
        if line[:4] in ("PASS", "SKIP", "FAIL", "ERRO")
    }
    assert lines["Quota block"].startswith("PASS")
    assert "monthly_exceeded" in lines["Quota block"] and "ACCESS BLOCKED" in lines["Quota block"]
    for name in ("Identity", "Allowed model", "Denied model", "Denied Region"):
        assert lines[name].startswith("SKIP") and "blocked by quota" in lines[name], name
    assert "Run the command again" not in result.out
    assert "This user is blocked by quota" in result.out
    assert result.code == 0


def test_quota_line_prints_the_figure_the_quota_api_decided_on(world):
    """gip validate --quota repeats the quota API's block message, which names the enforced figure (with server-side
    metering in max mode, the higher of the client and server figures); the documents point readers to it."""
    world.quota = FakeQuotaApi(body=quota_body("monthly_exceeded"))
    world.install(package_config={"quota_api_endpoint": QUOTA_URL})
    quota = controls(run("--quota --clear-cache"))["quota"]
    assert quota["status"] == "PASS"
    assert "Monthly quota exceeded: 2,000 / 1,000 tokens (200.0%)" in quota["detail"]


def test_quota_block_daily_with_monthly_alert_is_pass_without_claiming_the_monthly_mode_blocks(world):
    world.quota = FakeQuotaApi(body=quota_body("daily_exceeded", mode="alert"))
    world.install(package_config={"quota_api_endpoint": QUOTA_URL})
    quota = controls(run("--quota --clear-cache"))["quota"]
    assert quota["status"] == "PASS" and "daily_exceeded" in quota["detail"]


def test_quota_blocked_but_cached_credentials_served_is_undecided(world):
    """Without --clear-cache, credential-process serves cached credentials and the block is not tested."""
    world.quota = FakeQuotaApi(body=quota_body("monthly_exceeded"))
    world.install(package_config={"quota_api_endpoint": QUOTA_URL})
    result = run("--quota")
    quota = controls(result)["quota"]
    assert quota["status"] == "ERROR"
    assert "--clear-cache" in quota["detail"] and "monthly_exceeded" in quota["detail"]
    assert result.code == 2


def test_quota_blocked_but_credentials_issued_after_clearing_the_cache_is_a_failure(world):
    world.quota = FakeQuotaApi(body=quota_body("monthly_exceeded"))
    world.cp = FakeCredentialProcess(enforces_quota=False)
    world.install(package_config={"quota_api_endpoint": QUOTA_URL})
    result = run("--quota --clear-cache")
    quota = controls(result)["quota"]
    assert quota["status"] == "FAIL" and "not enforced" in quota["detail"]
    assert result.code == 1


def test_quota_answer_allowed_but_credential_process_blocks_is_undecided(world):
    world.quota = FakeQuotaApi(body=quota_body("within_quota"))
    world.cp = FakeCredentialProcess(creds_rc=1, creds_stderr=blocked_banner(quota_body("monthly_exceeded")["message"]))
    world.install(package_config={"quota_api_endpoint": QUOTA_URL})
    assert controls(run("--quota"))["quota"]["status"] == "ERROR"


@pytest.mark.parametrize(
    ("api", "status"),
    [
        (FakeQuotaApi(status=503, body="Service Unavailable"), "ERROR"),
        (FakeQuotaApi(error=OSError("connection refused")), "ERROR"),
        (FakeQuotaApi(status=401, body='{"message":"Unauthorized"}'), "FAIL"),
        (FakeQuotaApi(body=quota_body("missing_identity")), "FAIL"),
    ],
)
def test_a_refusal_at_sign_in_that_is_not_a_block_is_never_pass(world, api, status):
    """credential-process prints the same ACCESS BLOCKED banner when the quota check fails closed or refuses the
    token; only the API's exceeded messages show a block."""
    world.quota = api
    world.cp = FakeCredentialProcess(cached=False)
    world.install(package_config={"quota_api_endpoint": QUOTA_URL})
    result = run()
    assert controls(result)["quota"]["status"] == status
    for key in NEEDS_CREDENTIALS:
        assert controls(result)[key]["status"] == "ERROR", key


def test_quota_missing_identity_is_a_failure(world):
    """The quota API's missing_identity answer, as index.py builds it, is FAIL, not allowed/blocked."""
    world.quota = FakeQuotaApi(body=quota_body("missing_identity"))
    world.install(package_config={"quota_api_endpoint": QUOTA_URL})
    quota = controls(run("--quota"))["quota"]
    assert quota["status"] == "FAIL" and "missing_identity" in quota["detail"]


def test_quota_without_a_readable_id_token_is_undecided(world):
    """No ID token, no answer: never PASS."""
    world.quota = FakeQuotaApi(body=quota_body("monthly_exceeded"))
    world.cp = FakeCredentialProcess(token_rc=1)
    world.install(package_config={"quota_api_endpoint": QUOTA_URL})
    quota = controls(run("--quota"))["quota"]
    assert quota["status"] == "ERROR" and "ID token" in quota["detail"]
    assert world.quota.calls == []


@pytest.mark.parametrize(
    ("api", "status"),
    [
        (FakeQuotaApi(status=401, body="Unauthorized"), "FAIL"),
        (FakeQuotaApi(status=503, body="Service Unavailable"), "ERROR"),
        (FakeQuotaApi(status=429, body="Too Many Requests"), "ERROR"),
        (FakeQuotaApi(status=302, body=""), "ERROR"),
        (FakeQuotaApi(status=307, body=""), "ERROR"),
        (FakeQuotaApi(body=quota_body("check_failed")), "ERROR"),
        (FakeQuotaApi(body="not json"), "ERROR"),
        (FakeQuotaApi(error=OSError("connection refused")), "ERROR"),
    ],
)
def test_quota_errors(world, api, status):
    world.quota = api
    world.install(package_config={"quota_api_endpoint": QUOTA_URL})
    assert controls(run("--quota"))["quota"]["status"] == status


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_the_id_token_does_not_follow_a_redirect(validate, code):
    """A redirect from the quota endpoint must not carry the bearer token anywhere else (real HTTP, loopback)."""
    import http.server

    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - the http.server interface
            seen.append((self.path, self.headers.get("Authorization")))
            if self.path == "/check":
                self.send_response(code)
                self.send_header("Location", "/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                body = b'{"allowed": true, "reason": "within_quota"}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, _body = validate.urllib_get(f"http://127.0.0.1:{server.server_port}/check", "id-token-value", 5)
    finally:
        server.shutdown()
        server.server_close()
    assert status == code
    assert seen == [("/check", "Bearer id-token-value")]


def test_quota_skips_without_quota_monitoring(world):
    world.install()
    quota = controls(run("--quota"))["quota"]
    assert quota["status"] == "SKIP" and "not enabled" in quota["detail"]


def test_quota_fails_when_the_profile_enables_it_but_the_package_has_no_endpoint(world):
    world.install(make_profile(quota_monitoring_enabled=True))
    quota = controls(run("--quota"))["quota"]
    assert quota["status"] == "FAIL" and "gip package" in quota["detail"]


def test_quota_does_not_send_the_token_over_http(world):
    world.install(package_config={"quota_api_endpoint": "http://quota.example.com"})
    assert controls(run("--quota"))["quota"]["status"] == "ERROR"
    assert world.quota.calls == []


# ---- credential cache (optional) ---------------------------------------------------------------------------------
def test_clear_cache_runs_first_and_passes(world):
    world.install()
    cache = controls(run("--clear-cache"))["credential-cache"]
    assert cache["status"] == "PASS"
    assert "Cleared cached credentials" in cache["detail"]
    assert world.cp.calls[0] == ["--profile", "pilot", "--clear-cache"]


def test_clear_cache_is_skipped_unless_asked(world):
    world.install()
    run()
    assert all("--clear-cache" not in call for call in world.cp.calls)


def test_clear_cache_failure_fails(world):
    world.cp = FakeCredentialProcess(clear_rc=1, clear_stderr="Error: could not clear every cached token\n")
    world.install()
    result = run("--clear-cache")
    assert controls(result)["credential-cache"]["status"] == "FAIL"
    assert result.code == 1


# ---- paths this command does not check -------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("overrides", "package_config", "word"),
    [
        ({"auth_type": "idc", "sso_enabled": False}, {"auth_type": "idc", "sso_enabled": False}, "IAM Identity Center"),
        ({"auth_type": "none", "sso_enabled": False}, {"sso_enabled": False}, "own AWS credentials"),
    ],
)
def test_paths_without_this_samples_role_skip_every_control_and_exit_2(world, overrides, package_config, word):
    world.install(make_profile(**overrides), package_config=package_config, binary=False)
    result = run("--quota --clear-cache")
    assert set(status_of(result).values()) == {"SKIP"}
    assert all(word in c["detail"] for c in result.data["controls"])
    assert result.code == 2
    assert world.cp.calls == [] and world.aws.clients == []


@pytest.mark.parametrize(
    ("overrides", "package_config", "access_word", "quota_word", "cache_word"),
    [
        (
            {"auth_type": "idc", "sso_enabled": False},
            {"auth_type": "idc", "sso_enabled": False},
            "permission set",
            "credential-process",
            "token cache",
        ),
        (
            {"auth_type": "none", "sso_enabled": False},
            {"sso_enabled": False},
            "your own AWS credentials",
            "per-user identity",
            "used as they are",
        ),
    ],
)
def test_paths_without_this_samples_role_name_what_enforces_each_control(
    world, overrides, package_config, access_word, quota_word, cache_word
):
    """The four access lines name what decides access on that path. The quota and the credential cache are not
    the permission set's or the caller's policies: each of those two lines names its own enforcement point."""
    world.install(make_profile(**overrides), package_config=package_config, binary=False)
    result = run("--quota --clear-cache")
    enforced = {c["control"]: c["enforced_by"] for c in result.data["controls"]}
    for key in ("identity", "allowed-model", "denied-model", "denied-region"):
        assert access_word in enforced[key]
    assert quota_word in enforced["quota"] and access_word not in enforced["quota"]
    assert cache_word in enforced["credential-cache"] and access_word not in enforced["credential-cache"]


def test_a_gateway_profile_adds_a_skip_line_and_keeps_the_exit_code(world):
    world.install(make_profile(gateway_enabled=True))
    result = run()
    assert [c["control"] for c in result.data["controls"]] == [*CONTROL_KEYS, "gateway"]
    gateway = controls(result)["gateway"]
    assert gateway["status"] == "SKIP"
    assert "credential-process path only" in gateway["detail"]
    assert "gateway" in gateway["enforced_by"]
    assert result.code == 0


def test_a_gateway_profile_on_iam_identity_center_still_says_the_gateway_is_not_checked(world):
    profile = make_profile(auth_type="idc", sso_enabled=False, gateway_enabled=True)
    world.install(profile, package_config={"auth_type": "idc", "sso_enabled": False}, binary=False)
    result = run()
    assert status_of(result)["gateway"] == "SKIP"
    assert result.code == 2


# ---- exit codes and output -------------------------------------------------------------------------------------
def test_one_fail_and_one_undecided_exit_1(world):
    def outcome(region, model_id):
        if model_id.startswith("amazon."):
            return None  # unexpected success: FAIL
        if region not in US_REGIONS:
            return throttled()  # undecided
        return None

    world.aws = FakeAws(outcome=outcome)
    world.install()
    result = run()
    assert status_of(result)["denied-model"] == "FAIL" and status_of(result)["denied-region"] == "ERROR"
    assert result.code == 1


def test_no_profile_or_no_package_exits_1(world):
    assert run(json_output=False).code == 1  # no profile saved
    Config().save_profile(make_profile())
    result = run(json_output=False)
    assert result.code == 1
    assert "gip package" in result.out + result.err


def test_text_output_has_one_line_per_control_with_enforcement_point_and_link(world, validate):
    world.install(package_config={"quota_api_endpoint": QUOTA_URL})
    result = run("--quota --clear-cache", json_output=False)
    lines = [line for line in result.out.splitlines() if re.match(r"^(PASS|FAIL|SKIP|ERROR)\s", line)]
    assert len(lines) == len(CONTROL_KEYS)
    for line, key in zip(lines, CONTROL_KEYS, strict=True):
        assert validate.CONTROL_NAMES[key] in line
        assert "Enforced by:" in line
        assert validate.DOCS[key] in line
    # within_quota: no block to see, so the quota line is SKIP
    assert re.search(r"^Summary: 5 passed, 0 failed, 1 skipped, 0 could not be decided\.$", result.out, re.M)
    assert result.out.rstrip().splitlines()[-1] == f"This command was {LIVE_RUN}."
    assert "built and unit-tested" not in result.out


def test_cli_reference_quotes_the_printed_line():
    doc = " ".join((REPO_ROOT / "assets" / "docs" / "CLI_REFERENCE.md").read_text(encoding="utf-8").split())
    assert f'"This command was {LIVE_RUN}."' in doc


def test_json_note_names_the_live_run(world):
    world.install(package_config={"quota_api_endpoint": QUOTA_URL})
    assert run("--quota --clear-cache").data["note"] == LIVE_RUN


# ---- every document link resolves to a file and a heading ------------------------------------------------------
def _heading_text(raw):
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", raw)
    return re.sub(r"[`*_]", "", text).strip()


def _slug_github(raw):
    return re.sub(r"[^\w\- ]", "", _heading_text(raw).lower()).replace(" ", "-")


def _slug_mkdocs(raw):
    text = unicodedata.normalize("NFKD", _heading_text(raw)).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^\w\s-]", "", text).strip().lower()
    return re.sub(r"[-\s]+", "-", text)


def _anchors(path):
    github, mkdocs, fence = set(), set(), False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith("```"):
            fence = not fence
            continue
        if fence:
            continue
        match = re.match(r"^#{1,6}\s+(.*?)\s*#*\s*$", line)
        if match:
            github.add(_slug_github(match.group(1)))
            mkdocs.add(_slug_mkdocs(match.group(1)))
        for anchor in re.findall(r'<a\s+(?:id|name)="([^"]+)"', line):
            github.add(anchor)
            mkdocs.add(anchor)
    return github, mkdocs


def test_every_control_links_to_a_heading_that_exists(validate):
    assert set(validate.DOCS) == {*CONTROL_KEYS, "gateway"}
    for key, link in sorted(validate.DOCS.items()):
        path, _, anchor = link.partition("#")
        target = REPO_ROOT / path
        assert target.is_file(), f"{key}: {path} does not exist"
        assert anchor, f"{key}: {link} names no heading"
        github, mkdocs = _anchors(target)
        assert anchor in github and anchor in mkdocs, f"{key}: no heading #{anchor} in {path}"


# ---- the runner that executes credential-process ----------------------------------------------------------------
def test_run_live_returns_stdout_and_stderr_and_shows_stderr_as_it_runs(validate, tmp_path, capsys):
    script = "import sys; print('credentials'); print('open this URL to sign in', file=sys.stderr)"
    result = validate.run_live([sys.executable, "-c", script], tmp_path, 30)
    assert result.returncode == 0
    assert result.stdout.strip() == "credentials"
    assert "open this URL" in result.stderr
    assert "open this URL" in capsys.readouterr().err


def test_run_live_keeps_static_aws_keys_from_credential_process(validate, tmp_path, monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDFROMENV")
    script = "import os; print(os.environ.get('AWS_ACCESS_KEY_ID'))"
    assert validate.run_live([sys.executable, "-c", script], tmp_path, 30).stdout.strip() == "None"


def test_run_live_reports_a_timeout_and_a_missing_binary(validate, tmp_path):
    assert validate.run_live([sys.executable, "-c", "import time; time.sleep(20)"], tmp_path, 1).returncode is None
    missing = validate.run_live([str(tmp_path / "no-such-binary")], tmp_path, 5)
    assert missing.returncode is None and "could not start" in missing.stderr
