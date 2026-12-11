# ABOUTME: gip init --from-file prints the two notes the wizard prints: the Claude Desktop budget note and the
# ABOUTME: warning for a global cross-Region inference profile
"""`gip init --from-file` creates the same profile as the wizard, so its summary carries the wizard's two notes.

The wizard prints a note when it enables Claude Desktop support (every sign-in type except none) and a warning when
a global cross-Region inference profile is chosen. A profile created from an answers file enables Claude Desktop
support unless the file turns it off, and takes the profile the file names, with no wizard on screen.
"""

import json
from unittest.mock import patch

import pytest
import yaml
from cleo.testers.command_tester import CommandTester

from governed_inference_platform.cli.commands.cowork import DESKTOP_QUOTA_NOTICE
from governed_inference_platform.cli.commands.init import InitCommand
from governed_inference_platform.cli.commands.init_answers import GLOBAL_PROFILE_NOTICE
from governed_inference_platform.config import Config
from governed_inference_platform.models import resolve_model_for_tier

GLOBAL_HEADING = "Global inference profile:"


def _flat(text: str) -> str:
    return " ".join(text.split())


@pytest.fixture
def config_paths(tmp_path):
    config_dir = tmp_path / ".gip"
    profiles_dir = config_dir / "profiles"
    profiles_dir.mkdir(parents=True)
    config_file = config_dir / "config.json"
    config_file.write_text(json.dumps({"schema_version": "2.0", "active_profile": None}))
    with (
        patch.object(Config, "CONFIG_DIR", config_dir),
        patch.object(Config, "CONFIG_FILE", config_file),
        patch.object(Config, "PROFILES_DIR", profiles_dir),
        patch.object(InitCommand, "_stack_exists", side_effect=Exception("no creds")),
    ):
        yield profiles_dir


def _answers(profile: str = "us", **top) -> dict:
    return {
        "okta": {"domain": "company.okta.com", "client_id": "0oa0000000000000000"},
        "aws": {
            "region": "us-east-1",
            "selected_model": resolve_model_for_tier("sonnet", profile),
            "cross_region_profile": profile,
        },
        **top,
    }


def _init(args: str) -> int:
    return CommandTester(InitCommand()).execute(args)


def _summary(tmp_path, capsys, answers) -> tuple[str, dict]:
    path = tmp_path / "answers.yaml"
    path.write_text(yaml.safe_dump(answers))
    capsys.readouterr()
    assert _init(f"--from-file {path} --profile-name ci") == 0
    out = _flat(capsys.readouterr().out)
    return out, json.loads((tmp_path / ".gip" / "profiles" / "ci.json").read_text())


class TestClaudeDesktopNote:
    def test_printed_when_the_answers_file_leaves_claude_desktop_at_its_default(self, config_paths, tmp_path, capsys):
        out, saved = _summary(tmp_path, capsys, _answers())
        assert saved["cowork_3p_enabled"] is True
        assert _flat(DESKTOP_QUOTA_NOTICE) in out

    def test_printed_when_the_answers_file_enables_claude_desktop(self, config_paths, tmp_path, capsys):
        out, saved = _summary(tmp_path, capsys, _answers(cowork_3p={"enabled": True}))
        assert saved["cowork_3p_enabled"] is True
        assert _flat(DESKTOP_QUOTA_NOTICE) in out

    def test_not_printed_when_the_answers_file_turns_claude_desktop_off(self, config_paths, tmp_path, capsys):
        out, saved = _summary(tmp_path, capsys, _answers(cowork_3p={"enabled": False}))
        assert saved["cowork_3p_enabled"] is False
        assert "Claude Desktop usage is not counted" not in out

    def test_not_printed_for_sign_in_type_none(self, config_paths, tmp_path, capsys):
        answers = _answers(auth_type="none")
        del answers["okta"]
        out, saved = _summary(tmp_path, capsys, answers)
        assert saved["auth_type"] == "none"
        assert "Claude Desktop usage is not counted" not in out


class TestGlobalProfileWarning:
    def test_printed_for_a_global_profile_with_the_size_of_the_allow_list(self, config_paths, tmp_path, capsys):
        out, saved = _summary(tmp_path, capsys, _answers("global"))
        assert saved["cross_region_profile"] == "global"
        regions = saved["allowed_bedrock_regions"]
        assert len(regions) > 1
        assert GLOBAL_HEADING in out
        assert f"holds {len(regions)} Regions" in out
        assert _flat(GLOBAL_PROFILE_NOTICE) in out

    def test_printed_for_a_global_profile_with_a_hand_narrowed_allow_list(self, config_paths, tmp_path, capsys):
        answers = _answers("global")
        answers["aws"]["allowed_bedrock_regions"] = ["eu-central-1"]
        out, saved = _summary(tmp_path, capsys, answers)
        assert saved["allowed_bedrock_regions"] == ["eu-central-1"]
        assert GLOBAL_HEADING in out
        assert "holds 1 Region." in out
        assert "not where inference runs" in out

    @pytest.mark.parametrize("profile", ["us", "eu"])
    def test_not_printed_for_a_geographic_profile(self, config_paths, tmp_path, capsys, profile):
        out, saved = _summary(tmp_path, capsys, _answers(profile))
        assert saved["cross_region_profile"] == profile
        assert GLOBAL_HEADING not in out

    def test_the_wizard_prints_the_same_sentences(self):
        """One text for both paths: the wizard's warning ends with the shared notice."""
        import inspect

        from governed_inference_platform.cli.commands import init as init_mod

        assert "GLOBAL_PROFILE_NOTICE" in inspect.getsource(init_mod)
        assert (
            "limits which Amazon Bedrock endpoint a call is sent to, not where inference runs" in GLOBAL_PROFILE_NOTICE
        )
        assert "assets/docs/DEPLOYMENT.md (Organization-Wide Enforcement)" in GLOBAL_PROFILE_NOTICE
