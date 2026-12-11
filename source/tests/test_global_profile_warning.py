# ABOUTME: Pins the gip init warning for a global inference profile with a Region allow-list, and the service
# ABOUTME: control policy example that DEPLOYMENT.md carries under Organization-Wide Enforcement (Optional)

"""Global cross-Region inference profiles and the Region allow-list.

gip init always sets `allowed_bedrock_regions` from the chosen profile's destination Regions
(expand_region_sentinels), so every profile has an allow-list and the warning follows the `global` choice.
"""

import io
import json
import re
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import questionary

from governed_inference_platform.cli.commands.init import InitCommand
from governed_inference_platform.models import CLAUDE_MODELS, get_available_profiles_for_model

REPO = Path(__file__).resolve().parents[2]
AWS_PAGE = "https://docs.aws.amazon.com/bedrock/latest/userguide/global-cross-region-inference.html"


def _flat(text: str) -> str:
    return " ".join(text.split())


class _Stop(Exception):
    pass


def _model_with(profile: str) -> str:
    return next(k for k in CLAUDE_MODELS if profile in get_available_profiles_for_model(k))


def _run_model_step(profile: str):
    """Drive gip init through model and inference-profile selection; stop at the source-Region question."""
    model_key = _model_with(profile)
    progress = MagicMock()
    progress.get_last_step.return_value = "monitoring_complete"
    progress.get_saved_data.return_value = {
        "auth_type": "oidc",
        "sso_enabled": True,
        "aws": {"region": "us-east-1"},
        "monitoring": {"enabled": True, "mode": "sidecar"},
        "quota": {"enabled": True},
    }

    def confirm(message, *a, **k):
        prompt = MagicMock()
        prompt.ask.return_value = k.get("default", False)
        return prompt

    def select(message, *a, **k):
        text = str(message)
        if text in ("Source region for this model:", "Select source region for AWS configuration:"):
            raise _Stop()
        prompt = MagicMock()
        prompt.ask.return_value = {
            "Select Claude model:": model_key,
            "Select cross-region inference profile:": profile,
            "Cross-region inference profile for this model:": profile,
            "Distribution method:": "presigned-s3",
        }.get(text, k.get("default"))
        return prompt

    def text(message, *a, **k):
        prompt = MagicMock()
        prompt.ask.return_value = k.get("default", "") or ""
        return prompt

    out = io.StringIO()
    with (
        patch.object(questionary, "confirm", confirm),
        patch.object(questionary, "select", select),
        patch.object(questionary, "text", text),
        redirect_stdout(out),
    ):
        with pytest.raises(_Stop):
            InitCommand()._gather_configuration(progress)
    return _flat(out.getvalue())


class TestWizardWarning:
    def test_global_profile_warns(self):
        out = _run_model_step("global")
        assert "Global inference profile:" in out
        assert "Region allow-list" in out
        assert "limits which Amazon Bedrock endpoint a call is sent to, not where inference runs" in out
        assert "service control policy" in out
        assert "assets/docs/DEPLOYMENT.md" in out
        assert "Organization-Wide Enforcement" in out

    def test_global_warning_states_the_allow_list_is_always_set(self):
        out = _run_model_step("global")
        assert re.search(r"gip init sets the Region allow-list .* to this profile's \d+ destination Regions", out), out

    @pytest.mark.parametrize("profile", ["us", "eu"])
    def test_geographic_profile_does_not_warn(self, profile):
        out = _run_model_step(profile)
        assert "Global inference profile:" not in out
        assert "not where inference runs" not in out


def _section(doc: str, heading: str) -> str:
    start = doc.index(heading)
    following = re.search(r"^#{2,3} ", doc[start + len(heading) :], re.M)
    return doc[start : start + len(heading) + following.start()] if following else doc[start:]


def _scp(text: str) -> dict:
    blocks = re.findall(r"```json\n(.*?)```", text, re.S)
    matches = [json.loads(b) for b in blocks if "DenyGlobalCrossRegionInference" in b]
    assert len(matches) == 1, f"expected one policy block, found {len(matches)}"
    return matches[0]


class TestDeploymentDoc:
    HEADING = "### Organization-Wide Enforcement (Optional)"

    def test_heading_unchanged(self):
        doc = (REPO / "assets" / "docs" / "DEPLOYMENT.md").read_text(encoding="utf-8")
        assert self.HEADING in doc.splitlines()

    def test_policy_example_equals_the_companion_page(self):
        deployment = _section((REPO / "assets" / "docs" / "DEPLOYMENT.md").read_text(encoding="utf-8"), self.HEADING)
        companion = _section(
            (REPO / "assets" / "docs" / "BLOG_COMPANION.md").read_text(encoding="utf-8"),
            "## Region scoping and global inference profiles",
        )
        assert _scp(deployment) == _scp(companion)

    def test_policy_example_names_its_source_and_says_not_live_tested(self):
        deployment = _flat(
            _section((REPO / "assets" / "docs" / "DEPLOYMENT.md").read_text(encoding="utf-8"), self.HEADING)
        )
        assert AWS_PAGE in deployment
        assert "not live-tested" in deployment

    def test_companion_points_to_deployment(self):
        companion = _section(
            (REPO / "assets" / "docs" / "BLOG_COMPANION.md").read_text(encoding="utf-8"),
            "## Region scoping and global inference profiles",
        )
        assert "(DEPLOYMENT.md#organization-wide-enforcement-optional) carries this policy" in _flat(companion)

    def test_policy_statement_is_the_aws_one(self):
        """The statement the AWS page gives (AWS_PAGE, read on 2026-12-10), with a Sid added, in a policy document."""
        deployment = _section((REPO / "assets" / "docs" / "DEPLOYMENT.md").read_text(encoding="utf-8"), self.HEADING)
        statement = _scp(deployment)["Statement"][0]
        assert statement == {
            "Sid": "DenyGlobalCrossRegionInference",
            "Effect": "Deny",
            "Action": "bedrock:*",
            "Resource": "*",
            "Condition": {
                "StringEquals": {"aws:RequestedRegion": "unspecified"},
                "ArnLike": {"bedrock:InferenceProfileArn": "arn:aws:bedrock:*:*:inference-profile/global.*"},
            },
        }
