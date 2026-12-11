# ABOUTME: Guardrail scope is an explicit choice: the wizard proposes an include list, account-wide needs a record
# ABOUTME: Covers the wizard, the answers file, gip deploy guardrails, old profiles and the template text (ADR-0038)

"""Guardrail scope (ADR-0038).

An empty ``ModelIncludeList`` applies the enforced guardrail to every in-scope model call in the account
and Region, including workloads that have nothing to do with this deployment. ``gip`` now proposes an
include list from the models the profile configures, and deploys an empty list only when the profile
records ``guardrails_account_wide: true``.

Names are looked up inside each test (``deploy.<name>``), so that on a tree without the feature every test
fails on its own assertion rather than the module failing to import.
"""

import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import yaml
from cleo.testers.command_tester import CommandTester

from governed_inference_platform.cli.commands import deploy
from governed_inference_platform.cli.commands import init as init_mod
from governed_inference_platform.cli.commands.init import InitCommand
from governed_inference_platform.cli.commands.init_answers import build_config_from_answers
from governed_inference_platform.config import Config, Profile
from governed_inference_platform.models import invalid_guardrail_include_ids, resolve_model_for_tier

TEMPLATE = Path(__file__).resolve().parents[2] / "deployment" / "infrastructure" / "guardrails-enforcement.yaml"

# The selected model and tier defaults come from the catalog, so the tests follow catalog updates.
SELECTED = resolve_model_for_tier("sonnet", "us")
OVERLAY = {
    "example-9": {
        "name": "Claude Example 9",
        "base_model_id": "anthropic.claude-example-9-v1:0",
        "profiles": {
            "us": {
                "model_id": "us.anthropic.claude-example-9-v1:0",
                "source_regions": ["us-east-1"],
                "destination_regions": ["us-east-1"],
            }
        },
    }
}
LISTED = ["anthropic.claude-haiku-4-5-20251001-v1:0", "anthropic.claude-sonnet-4-6"]


def _fm(model_id: str) -> str:
    """Foundation-model form of a cross-Region inference profile ID (drop the geography prefix)."""
    return model_id.split(".", 1)[1]


def _profile(**overrides) -> Profile:
    data = {
        "name": "test",
        "provider_domain": "company.okta.com",
        "client_id": "0oa1example2",
        "credential_storage": "session",
        "aws_region": "us-east-1",
        "identity_pool_name": "gip-test",
        "provider_type": "okta",
        "allowed_bedrock_regions": ["us-east-1", "us-west-2"],
        "selected_model": SELECTED,
        "cross_region_profile": "us",
    }
    data.update(overrides)
    return Profile.from_dict(data)


def _tier_defaults_fm() -> set[str]:
    """Foundation-model IDs of the tier defaults `gip package` writes into the Claude Code settings."""
    return {_fm(resolve_model_for_tier(tier, "us")) for tier in ("haiku", "sonnet", "opus")}


# --- The proposed include list ----------------------------------------------------------------------


class TestProposedIncludeList:
    def test_claude_only_profile_proposes_its_models_as_foundation_model_ids(self):
        proposed, notes = deploy.guardrails_proposed_include_list(_profile())

        assert proposed, "a Claude profile must get a proposal"
        assert invalid_guardrail_include_ids(proposed) == [], proposed
        assert len(proposed) == len(set(proposed))
        assert _fm(SELECTED) in proposed
        assert _tier_defaults_fm() <= set(proposed)
        assert not any(m.startswith("openai.") for m in proposed)
        # The auth stack allows every Anthropic model, so the proposal says what it leaves out.
        assert any("every Anthropic model" in n and "not guarded" in n for n in notes), notes

    def test_openai_models_add_the_default_openai_model(self):
        from governed_inference_platform.cli.utils.harness_configs import CODEX_DEFAULT_OPENAI_MODEL

        claude_only, _ = deploy.guardrails_proposed_include_list(_profile())
        proposed, notes = deploy.guardrails_proposed_include_list(_profile(allow_openai_models=True))

        assert CODEX_DEFAULT_OPENAI_MODEL in proposed
        assert set(proposed) == set(claude_only) | {CODEX_DEFAULT_OPENAI_MODEL}
        assert invalid_guardrail_include_ids(proposed) == []
        assert any("OpenAI" in n and "not been verified" in n for n in notes), notes

    def test_extra_models_overlay_is_proposed(self):
        proposed, _ = deploy.guardrails_proposed_include_list(_profile(extra_models=OVERLAY))
        assert "anthropic.claude-example-9-v1:0" in proposed

    def test_policy_that_allows_every_model_still_gets_a_finite_proposal_and_says_so(self):
        """restrict_to_anthropic_models false: the auth policy allows foundation-model/*, not a list."""
        proposed, notes = deploy.guardrails_proposed_include_list(_profile(restrict_to_anthropic_models=False))

        assert _fm(SELECTED) in proposed and _tier_defaults_fm() <= set(proposed)
        assert any("every Bedrock model" in n and "not guarded" in n for n in notes), notes

    def test_application_inference_profiles_are_named_as_a_gap(self):
        arn = "arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/abcdefghijkl"
        proposed, notes = deploy.guardrails_proposed_include_list(_profile(inference_profile_sonnet_arn=arn))

        assert arn not in proposed and invalid_guardrail_include_ids(proposed) == []
        assert any("application inference profile" in n for n in notes), notes

    def test_wizard_dict_shape_without_restrict_field(self):
        """The wizard and the answers file have no restrict_to_anthropic_models: the note covers both cases."""
        target = SimpleNamespace(
            selected_model=SELECTED,
            cross_region_profile="us",
            extra_models={},
            allow_openai_models=False,
            aws_region="us-east-1",
        )
        proposed, notes = deploy.guardrails_proposed_include_list(target)
        assert _fm(SELECTED) in proposed
        assert any("restrict_to_anthropic_models" in n for n in notes), notes


# --- The wizard -------------------------------------------------------------------------------------


def _wizard_config(**guardrails) -> dict:
    return {
        "aws": {
            "region": "us-east-1",
            "selected_model": SELECTED,
            "cross_region_profile": "us",
            "allow_openai_models": False,
        },
        "extra_models": {},
        "guardrails": {"enabled": True, "content_filter_strength": "MEDIUM", "safeguard_tier": "CLASSIC", **guardrails},
    }


def _run_scope(config, account_wide, text_answer="<accept>"):
    """Drive _prompt_guardrails_scope. account_wide and text_answer are one answer or a list of answers in
    order; a text answer of "<accept>" returns the prompt's default."""
    calls = {"confirm": [], "text": []}
    confirms = list(account_wide) if isinstance(account_wide, list) else [account_wide]
    texts = list(text_answer) if isinstance(text_answer, list) else [text_answer]

    def confirm(message, *args, **kwargs):
        calls["confirm"].append({"message": message, **kwargs})
        prompt = MagicMock()
        prompt.ask.return_value = confirms.pop(0)
        return prompt

    def text(message, *args, **kwargs):
        calls["text"].append({"message": message, **kwargs})
        answer = texts.pop(0)
        prompt = MagicMock()
        prompt.ask.return_value = kwargs.get("default", "") if answer == "<accept>" else answer
        return prompt

    with (
        patch.object(init_mod.questionary, "confirm", side_effect=confirm),
        patch.object(init_mod.questionary, "text", side_effect=text),
    ):
        result = InitCommand()._prompt_guardrails_scope(config)
    calls["confirm"] = calls["confirm"][0] if len(calls["confirm"]) == 1 else calls["confirm"]
    if not calls["text"]:
        del calls["text"]
    elif len(calls["text"]) == 1:
        calls["text"] = calls["text"][0]
    return result, calls


class TestWizard:
    def test_account_wide_question_defaults_to_no_and_says_what_it_affects(self):
        _, calls = _run_scope(_wizard_config(), account_wide=False)

        assert calls["confirm"]["default"] is False
        message = calls["confirm"]["message"]
        assert "every in-scope model call in this account and Region" in message
        assert "nothing to do with this deployment" in message

    def test_pressing_enter_saves_the_proposed_list(self):
        config = _wizard_config()
        proposed, _ = deploy.guardrails_proposed_include_list(
            SimpleNamespace(
                selected_model=SELECTED,
                cross_region_profile="us",
                extra_models={},
                allow_openai_models=False,
                aws_region="us-east-1",
            )
        )
        result, calls = _run_scope(config, account_wide=False)

        assert result is True
        assert config["guardrails"]["model_include_list"] == proposed
        assert config["guardrails"]["account_wide"] is False
        assert calls["text"]["default"] == ", ".join(proposed)

    def test_empty_list_is_saved_only_after_yes(self):
        config = _wizard_config(model_include_list=["anthropic.claude-sonnet-4-6"])
        result, calls = _run_scope(config, account_wide=True)

        assert result is True
        assert config["guardrails"]["model_include_list"] == []
        assert config["guardrails"]["account_wide"] is True
        assert "text" not in calls  # no list question after Yes

    def test_list_answer_rejects_all_and_inference_profile_ids(self):
        _, calls = _run_scope(_wizard_config(), account_wide=False)
        validate = calls["text"]["validate"]

        assert isinstance(validate("ALL"), str)
        assert isinstance(validate("anthropic.claude-sonnet-4-6, ALL"), str)
        assert isinstance(validate("us.anthropic.claude-haiku-4-5-20251001-v1:0"), str)
        assert validate("anthropic.claude-haiku-4-5-20251001-v1:0, anthropic.claude-sonnet-4-6") is True

    def test_an_emptied_list_goes_back_to_the_every_model_question(self):
        """Clearing the list is not a way to every model: the default-No question comes back."""
        config = _wizard_config(model_include_list=list(LISTED))
        result, calls = _run_scope(
            config, account_wide=[False, False], text_answer=["  ,  ", "anthropic.claude-sonnet-4-6"]
        )

        assert result is True
        assert len(calls["confirm"]) == 2 and all(c["default"] is False for c in calls["confirm"])
        assert config["guardrails"]["model_include_list"] == ["anthropic.claude-sonnet-4-6"]
        assert config["guardrails"]["account_wide"] is False

        config = _wizard_config(model_include_list=list(LISTED))
        result, _ = _run_scope(config, account_wide=[False, True], text_answer=[""])
        assert result is True
        assert config["guardrails"]["model_include_list"] == [] and config["guardrails"]["account_wide"] is True

    def test_edited_list_is_saved_as_entered(self):
        config = _wizard_config()
        result, _ = _run_scope(
            config, account_wide=False, text_answer=" anthropic.claude-sonnet-4-6 ,openai.gpt-oss-120b-1:0 "
        )

        assert result is True
        assert config["guardrails"]["model_include_list"] == ["anthropic.claude-sonnet-4-6", "openai.gpt-oss-120b-1:0"]
        assert config["guardrails"]["account_wide"] is False

    def test_a_saved_list_is_the_default_on_a_rerun(self):
        config = _wizard_config(model_include_list=list(LISTED))
        _, calls = _run_scope(config, account_wide=False)
        assert calls["text"]["default"] == ", ".join(LISTED)

    def test_a_saved_account_wide_choice_is_asked_again_with_default_no(self):
        config = _wizard_config(model_include_list=[], account_wide=True)
        _, calls = _run_scope(config, account_wide=False)

        assert calls["confirm"]["default"] is False
        assert config["guardrails"]["account_wide"] is False
        assert config["guardrails"]["model_include_list"]

    def test_ctrl_c_aborts_without_changing_the_scope(self):
        for account_wide, text_answer in ((None, "<accept>"), (False, None)):
            config = _wizard_config(model_include_list=list(LISTED))
            result, _ = _run_scope(config, account_wide=account_wide, text_answer=text_answer)
            assert result is False
            assert config["guardrails"]["model_include_list"] == LISTED
            assert "account_wide" not in config["guardrails"]

    def test_no_proposal_means_the_administrator_types_the_list(self):
        config = _wizard_config()
        with patch.object(deploy, "guardrails_proposed_include_list", return_value=([], ["no models"])):
            result, calls = _run_scope(config, account_wide=False, text_answer="anthropic.claude-sonnet-4-6")

        assert calls["text"]["default"] == ""
        assert result is True and config["guardrails"]["model_include_list"] == ["anthropic.claude-sonnet-4-6"]

    def test_scope_is_asked_after_the_models_are_chosen(self):
        import inspect

        source = inspect.getsource(InitCommand._gather_configuration)
        scope_call = source.index("self._prompt_guardrails_scope(config)")
        assert scope_call > source.index('config["aws"]["allow_openai_models"] = bool(allow_openai)')
        assert scope_call > source.index("self._prompt_guardrails(config)")
        assert 'config.get("guardrails", {}).get("enabled")' in source[scope_call - 200 : scope_call]


# --- An OpenAI default model the include-list pattern can't name -------------------------------------

# A base ID with a second dot, as the next GPT default has: the documented IncludedModels pattern allows one.
TWO_DOT_OPENAI = "openai.gpt-6.2-sol"


@pytest.fixture
def two_dot_openai_default():
    with patch("governed_inference_platform.cli.utils.harness_configs.CODEX_DEFAULT_OPENAI_MODEL", TWO_DOT_OPENAI):
        yield


@pytest.mark.usefixtures("two_dot_openai_default")
class TestOpenAIDefaultTheListCannotName:
    def test_proposal_leaves_it_out_and_says_what_that_means(self):
        assert invalid_guardrail_include_ids([TWO_DOT_OPENAI]) == [TWO_DOT_OPENAI]
        claude_only, _ = deploy.guardrails_proposed_include_list(_profile())
        proposed, notes = deploy.guardrails_proposed_include_list(_profile(allow_openai_models=True))

        assert proposed == claude_only and invalid_guardrail_include_ids(proposed) == []
        note = next((n for n in notes if TWO_DOT_OPENAI in n), "")
        # What is known: the documented pattern allows one dot, gip refuses the ID to stay within it, the API
        # accepted such an ID in one direct call (LV-20), CloudFormation was not tried with one and refused an
        # inference profile ID with a second dot earlier, and the rest is not tested. Never "can't".
        assert "documented IncludedModels pattern allows one dot" in note, notes
        assert "gip refuses it to stay within that pattern" in note, note
        assert "accepted such an ID in one direct call" in note and "LV-20" in note, note
        assert "No OpenAI model ID with a second dot was tried through CloudFormation" in note, note
        assert "refused an inference profile ID with a second dot (2026-11-07)" in note, note
        assert "whether such an entry guards the model's calls has not been tested" in note, note
        assert "whether CloudFormation accepts" not in note, note
        assert "every model" in note, note
        assert "can't" not in note, note

    @pytest.mark.parametrize("where", ["preflight", "wizard", "answers-file"])
    def test_a_refused_two_dot_id_is_outside_the_documented_pattern_not_unaccepted(self, where):
        """gip refuses an ID the documented IncludedModels pattern does not allow; the messages say that, and not
        that Bedrock does not accept it (the API accepted a two-dot ID in one direct call, LV-20)."""
        if where == "preflight":
            ok, message = deploy.guardrails_preflight(_profile(guardrails_model_include_list=[TWO_DOT_OPENAI]))
            assert not ok
        elif where == "wizard":
            _, calls = _run_scope(_wizard_config(), account_wide=False)
            message = calls["text"]["validate"](TWO_DOT_OPENAI)
        else:
            _, errors = _guardrail_errors(_answers(model_include_list=[TWO_DOT_OPENAI]))
            message = errors[0]
        assert TWO_DOT_OPENAI in message, message
        assert "outside the documented includedmodels pattern" in message.lower(), message
        assert "doesn't accept" not in message, message
        assert "foundation-model IDs" in message, message

    def test_wizard_default_passes_its_own_validator(self):
        config = _wizard_config()
        config["aws"]["allow_openai_models"] = True
        result, calls = _run_scope(config, account_wide=False)

        assert result is True
        assert calls["text"]["validate"](calls["text"]["default"]) is True
        assert TWO_DOT_OPENAI not in config["guardrails"]["model_include_list"]
        assert invalid_guardrail_include_ids(config["guardrails"]["model_include_list"]) == []

    def test_answers_file_without_a_list_is_accepted(self):
        answers = _answers()
        answers["aws"]["allow_openai_models"] = True
        config, errors = _guardrail_errors(answers)

        assert errors == []
        assert config["guardrails"]["model_include_list"]
        assert TWO_DOT_OPENAI not in config["guardrails"]["model_include_list"]


# --- gip deploy guardrails --------------------------------------------------------------------------


class TestPreflight:
    def test_empty_list_is_refused_without_the_recorded_choice(self):
        ok, msg = deploy.guardrails_preflight(_profile(guardrails_enabled=True))

        assert not ok
        assert "every in-scope model call" in msg and "nothing to do with this deployment" in msg
        # Both ways out, with the exact profile field and answers-file key.
        assert "guardrails_model_include_list" in msg and "guardrails.model_include_list" in msg
        assert '"guardrails_account_wide": true' in msg and "guardrails.account_wide: true" in msg
        # A proposal to copy.
        assert _fm(SELECTED) in msg

    def test_empty_list_is_accepted_with_the_recorded_choice(self):
        assert deploy.guardrails_preflight(_profile(guardrails_enabled=True, guardrails_account_wide=True)) == (
            True,
            None,
        )

    def test_all_keyword_counts_as_every_model(self):
        ok, msg = deploy.guardrails_preflight(_profile(guardrails_model_include_list=["ALL"]))
        assert not ok and "ALL" in msg and "guardrails_account_wide" in msg
        assert deploy.guardrails_preflight(
            _profile(guardrails_model_include_list=["ALL"], guardrails_account_wide=True)
        ) == (True, None)

    def test_listed_models_need_no_recorded_choice(self):
        assert deploy.guardrails_preflight(_profile(guardrails_model_include_list=list(LISTED))) == (True, None)

    def test_recorded_choice_with_a_list_is_contradictory(self):
        ok, msg = deploy.guardrails_preflight(
            _profile(guardrails_model_include_list=list(LISTED), guardrails_account_wide=True)
        )
        assert not ok and "guardrails_account_wide" in msg and "only to those" in msg

    def test_recorded_choice_must_be_a_json_boolean(self):
        for value in ("true", "yes", 1):
            ok, msg = deploy.guardrails_preflight(_profile(guardrails_account_wide=value))
            assert not ok and "guardrails_account_wide must be true or false" in msg, value

    def test_other_preflight_messages_come_before_the_scope_check(self):
        """An old profile with an empty list still hears about its own mistakes first (scope is checked last)."""
        cases = {
            "guardrails_content_filter_strength must be one of": {"guardrails_content_filter_strength": "EXTREME"},
            "foundation-model IDs": {"guardrails_model_include_list": ["us.anthropic.claude-haiku-4-5-20251001-v1:0"]},
            "guardrails_kms_key_arn must be in the guardrails region": {
                "allowed_bedrock_regions": ["us-east-1"],
                "guardrails_kms_key_arn": "arn:aws:kms:us-west-2:123456789012:key/00000000-1111-2222-3333-444444444444",
            },
        }
        for expected, overrides in cases.items():
            ok, msg = deploy.guardrails_preflight(_profile(guardrails_enabled=True, **overrides))
            assert not ok and expected in msg, (expected, msg)


def _run_deploy(profile, args):
    """Run gip deploy with the profile; boto3 must not be reached before the refusal."""
    with (
        patch.object(deploy, "Config") as MockConfig,
        patch.object(deploy, "CloudFormationManager") as MockCFM,
        patch("boto3.client", side_effect=AssertionError("AWS call before the scope check")),
        patch("boto3.Session", side_effect=AssertionError("AWS session before the scope check")),
        patch.object(deploy.DeployCommand, "_deploy_stack") as deploy_stack,
    ):
        MockConfig.load.return_value.get_profile.return_value = profile
        MockConfig.load.return_value.active_profile = "test"
        tester = CommandTester(deploy.DeployCommand())
        rc = tester.execute(args)
        return rc, tester.io.fetch_output(), deploy_stack, MockCFM


class TestDeployCommand:
    @pytest.mark.parametrize("args", ["guardrails", "guardrails --dry-run", "guardrails --show-commands", ""])
    def test_every_deploy_path_refuses_an_unrecorded_empty_list_before_aws(self, args, capsys):
        rc, out, deploy_stack, cfm = _run_deploy(_profile(guardrails_enabled=True), args)
        out += capsys.readouterr().out

        assert rc == 1, out
        assert "guardrails_account_wide" in out
        deploy_stack.assert_not_called()
        cfm.return_value.get_stack_status.assert_not_called()

    def test_recorded_choice_lets_the_stack_through(self, capsys):
        profile = _profile(guardrails_enabled=True, guardrails_account_wide=True)
        with (
            patch.object(deploy, "Config") as MockConfig,
            patch.object(deploy, "CloudFormationManager") as MockCFM,
        ):
            MockConfig.load.return_value.get_profile.return_value = profile
            MockConfig.load.return_value.active_profile = "test"
            MockCFM.return_value.get_stack_status.return_value = None
            rc = CommandTester(deploy.DeployCommand()).execute("guardrails --show-commands")
        out = capsys.readouterr().out
        assert rc == 0, out
        assert "guardrails-enforcement.yaml" in out
        # The printed `aws cloudformation deploy` keeps an omitted parameter's existing value on a stack
        # that already exists, so the recorded every-model choice names the empty list explicitly (and an
        # unset KMS key its empty value), as the boto3 path's template default does.
        assert re.search(r"ModelIncludeList=(\s|$)", out), out
        assert re.search(r"KmsKeyArn=(\s|$)", out), out

    def test_show_commands_passes_a_list_and_a_kms_key_as_set(self, capsys):
        kms = "arn:aws:kms:us-east-1:123456789012:key/00000000-1111-2222-3333-444444444444"
        profile = _profile(
            guardrails_enabled=True,
            guardrails_model_include_list=list(LISTED),
            allowed_bedrock_regions=["us-east-1"],
            guardrails_kms_key_arn=kms,
        )
        with (
            patch.object(deploy, "Config") as MockConfig,
            patch.object(deploy, "CloudFormationManager") as MockCFM,
        ):
            MockConfig.load.return_value.get_profile.return_value = profile
            MockConfig.load.return_value.active_profile = "test"
            MockCFM.return_value.get_stack_status.return_value = None
            rc = CommandTester(deploy.DeployCommand()).execute("guardrails --show-commands")
        out = capsys.readouterr().out
        assert rc == 0, out
        assert f"ModelIncludeList={','.join(LISTED)}" in out
        assert f"KmsKeyArn={kms}" in out
        assert out.count("ModelIncludeList=") == 1 and out.count("KmsKeyArn=") == 1, out


class TestBuildParams:
    def test_non_empty_list_parameters_are_unchanged(self):
        params = deploy.build_guardrails_params(_profile(guardrails_model_include_list=list(LISTED)), "us-east-1")
        assert params == [
            "GuardrailName=gip-test-guardrail",
            "ContentFilterStrength=MEDIUM",
            f"ModelIncludeList={','.join(LISTED)}",
        ]

    def test_account_wide_deploys_what_an_empty_list_deployed_before(self):
        params = deploy.build_guardrails_params(_profile(guardrails_account_wide=True), "us-east-1")
        assert params == ["GuardrailName=gip-test-guardrail", "ContentFilterStrength=MEDIUM"]


# --- The answers file (gip init --from-file, the GitOps path and gip console) -----------------------


def _answers(**guardrails) -> dict:
    return {
        "okta": {"domain": "company.okta.com", "client_id": "0oa0000000000000000"},
        "aws": {"region": "us-east-1", "selected_model": SELECTED},
        "guardrails": {"enabled": True, **guardrails},
    }


def _guardrail_errors(answers):
    config, errors = build_config_from_answers(answers)
    return config, [e for e in errors if e.startswith("guardrails.")]


class TestAnswersFile:
    def test_omitted_list_takes_the_wizard_proposal(self):
        config, errors = _guardrail_errors(_answers())
        proposed, _ = deploy.guardrails_proposed_include_list(_profile())

        assert errors == []
        assert config["guardrails"]["model_include_list"] == proposed
        assert config["guardrails"]["account_wide"] is False

    def test_explicit_empty_list_needs_account_wide(self):
        _, errors = _guardrail_errors(_answers(model_include_list=[]))
        assert len(errors) == 1, errors
        assert errors[0].startswith("guardrails.model_include_list:")
        assert "guardrails.account_wide: true" in errors[0] and "every in-scope model call" in errors[0]

    def test_all_keyword_needs_account_wide(self):
        _, errors = _guardrail_errors(_answers(model_include_list=["ALL"]))
        assert len(errors) == 1 and "guardrails.account_wide" in errors[0], errors

    def test_account_wide_true_keeps_the_list_empty(self):
        for answers in (_answers(account_wide=True), _answers(account_wide=True, model_include_list=[])):
            config, errors = _guardrail_errors(answers)
            assert errors == []
            assert config["guardrails"]["model_include_list"] == []
            assert config["guardrails"]["account_wide"] is True

    def test_account_wide_must_be_a_boolean(self):
        _, errors = _guardrail_errors(_answers(account_wide="yes", model_include_list=[]))
        assert any(e.startswith("guardrails.account_wide: must be true or false") for e in errors), errors

    def test_account_wide_with_a_list_is_contradictory(self):
        _, errors = _guardrail_errors(_answers(account_wide=True, model_include_list=list(LISTED)))
        assert len(errors) == 1 and "guardrails.account_wide" in errors[0], errors

    def test_disabled_guardrails_need_no_scope(self):
        config, errors = _guardrail_errors(_answers(enabled=False))
        assert errors == [] and config["guardrails"]["model_include_list"] == []

    @pytest.mark.parametrize("account_wide", [False, True])
    @pytest.mark.parametrize("entries", [[" "], ["", "anthropic.claude-sonnet-4-6"], ["anthropic.a,anthropic.b"]])
    def test_a_malformed_entry_gives_one_error_on_the_list(self, entries, account_wide):
        """The shape error is the one to fix; the scope check would read the list differently (stripped)."""
        _, errors = _guardrail_errors(_answers(model_include_list=entries, account_wide=account_wide))
        assert len(errors) == 1 and errors[0].startswith("guardrails.model_include_list: must be a list"), errors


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


def _init(args: str) -> int:
    return CommandTester(InitCommand()).execute(args)


class TestRoundTrip:
    def test_account_wide_survives_from_file_and_export(self, config_paths, tmp_path):
        answers = tmp_path / "answers.yaml"
        answers.write_text(yaml.safe_dump(_answers(account_wide=True)))
        assert _init(f"--from-file {answers} --profile-name ci") == 0
        saved = json.loads((config_paths / "ci.json").read_text())
        assert saved["guardrails_account_wide"] is True and saved["guardrails_model_include_list"] == []

        exported = tmp_path / "exported.yaml"
        assert _init(f"--export-answers {exported} --profile-name ci") == 0
        data = yaml.safe_load(exported.read_text())
        assert data["guardrails"]["account_wide"] is True
        config, errors = build_config_from_answers(data)
        assert errors == [] and config["guardrails"]["account_wide"] is True

    def test_derived_list_is_saved_and_exported(self, config_paths, tmp_path):
        answers = tmp_path / "answers.yaml"
        answers.write_text(yaml.safe_dump(_answers()))
        assert _init(f"--from-file {answers} --profile-name ci") == 0
        saved = json.loads((config_paths / "ci.json").read_text())
        assert saved["guardrails_account_wide"] is False
        assert _fm(SELECTED) in saved["guardrails_model_include_list"]

    def test_wizard_restore_carries_the_choice(self):
        profile = _profile(guardrails_enabled=True, guardrails_account_wide=True)
        fake = Config()
        with (
            patch.object(Config, "load", return_value=fake),
            patch.object(fake, "get_profile", return_value=profile),
            patch.object(InitCommand, "_stack_exists", side_effect=Exception("no creds")),
        ):
            rebuilt = InitCommand()._check_existing_deployment("test")
        assert rebuilt["guardrails"]["account_wide"] is True


class TestLiveRunInTheNotes:
    """What LV-20 ran (generic OIDC, Direct STS, eu-central-1, Classic tier, Claude Sonnet 5, 2026-12-11): a listed
    foundation-model ID guarded calls through eu. and global. cross-Region profiles. The global-profile note and
    the preflight message say so and name what stays not live-tested (LIVE_VALIDATION.md, LV-20)."""

    def test_global_profile_note_names_the_live_run_and_what_stays_untested(self):
        _, notes = deploy.guardrails_proposed_include_list(_profile(cross_region_profile="global"))
        note = next(n for n in notes if "global cross-Region" in n)
        assert "LV-20" in note and "Claude Sonnet 5" in note and "eu-central-1" in note, note
        assert "Classic tier" in note, note
        assert "not live-tested with the Standard tier, other source Regions or the OpenAI models" in note, note
        assert "has not been tested" not in note, note

    def test_preflight_message_extends_the_verified_profiles(self):
        ok, message = deploy.guardrails_preflight(
            _profile(guardrails_model_include_list=["us.anthropic.claude-haiku-4-5-20251001-v1:0"])
        )
        assert not ok
        assert (
            "verified for us. with Claude Haiku 4.5, and for eu. and global. with Claude Sonnet 5 "
            "(eu-central-1, Classic tier; assets/docs/LIVE_VALIDATION.md, LV-20)"
        ) in message, message


class TestFromFileSummaryNotes:
    """gip init --from-file proposes the include list when the answers file leaves it out, as the wizard does. Its
    summary prints the notes the wizard prints with that proposal (a default model the list leaves out, global
    cross-Region profiles), and no proposal notes when the answers file gives the list."""

    def _summary(self, tmp_path, capsys, answers) -> str:
        path = tmp_path / "answers.yaml"
        path.write_text(yaml.safe_dump(answers))
        capsys.readouterr()
        assert _init(f"--from-file {path} --profile-name ci") == 0
        return " ".join(capsys.readouterr().out.split())

    @pytest.mark.usefixtures("two_dot_openai_default")
    def test_omitted_list_prints_the_notes_the_wizard_prints(self, config_paths, tmp_path, capsys):
        from governed_inference_platform.cli.commands.init_answers import guardrails_scope_target

        answers = _answers()
        answers["aws"].update(
            selected_model=resolve_model_for_tier("sonnet", "global"),
            cross_region_profile="global",
            allow_openai_models=True,
        )
        config, errors = build_config_from_answers(answers)
        assert errors == []
        _, notes = deploy.guardrails_proposed_include_list(guardrails_scope_target(config))
        assert any(TWO_DOT_OPENAI in n for n in notes) and any("global cross-Region" in n for n in notes), notes

        text = self._summary(tmp_path, capsys, answers)
        scope = text[text.index("Guardrail scope:") :]
        assert "proposed from the models this profile configures" in scope, scope
        for note in notes:
            assert " ".join(note.split()) in scope, note

    def test_given_list_prints_no_proposal_notes(self, config_paths, tmp_path, capsys):
        text = self._summary(tmp_path, capsys, _answers(model_include_list=[_fm(SELECTED)]))
        assert f"Guardrail scope: {_fm(SELECTED)}" in text
        assert "proposed from the models" not in text and "not guarded by this enforcement" not in text


# --- Profiles saved by an earlier version ------------------------------------------------------------


class TestOldProfiles:
    def test_profile_without_the_field_loads_as_not_recorded(self):
        assert _profile().guardrails_account_wide is False
        assert _profile(guardrails={"enabled": True}).guardrails_account_wide is False
        assert _profile(guardrails={"enabled": True, "account_wide": True}).guardrails_account_wide is True

    def test_enabled_profile_with_an_empty_list_is_refused_and_told_how_to_continue(self, tmp_path):
        """A profile that `gip deploy guardrails` deployed yesterday: guardrails on, no list, no new field."""
        old = {
            "name": "old",
            "provider_domain": "company.okta.com",
            "client_id": "0oa1example2",
            "credential_storage": "session",
            "aws_region": "us-east-1",
            "identity_pool_name": "gip-old",
            "allowed_bedrock_regions": ["us-east-1"],
            "selected_model": SELECTED,
            "cross_region_profile": "us",
            "guardrails_enabled": True,
            "guardrails_name": "",
            "guardrails_content_filter_strength": "MEDIUM",
            "guardrails_safeguard_tier": "CLASSIC",
            "guardrails_model_include_list": [],
            "guardrails_kms_key_arn": None,
        }
        profile = Profile.from_dict(json.loads(json.dumps(old)))
        ok, msg = deploy.guardrails_preflight(profile)
        assert not ok and '"guardrails_account_wide": true' in msg

        profile.guardrails_account_wide = True
        assert deploy.guardrails_preflight(profile) == (True, None)


# --- Template: default unchanged, description says what it does -------------------------------------


def test_template_default_is_unchanged_and_described():
    class _Loader(yaml.SafeLoader):
        pass

    _Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    # A SafeLoader subclass that loads CloudFormation tags as None, so yaml.load here is safe.
    template = yaml.load(TEMPLATE.read_text(encoding="utf-8"), Loader=_Loader)  # nosec B506
    parameter = template["Parameters"]["ModelIncludeList"]

    assert parameter["Default"] == ""
    description = " ".join(parameter["Description"].split())
    assert "every in-scope model call" in description
    assert "nothing to do with this deployment" in description


# --- gip console: the module card says which models -------------------------------------------------


def test_console_module_says_which_models_and_where_every_model_is_chosen():
    """The console sends only guardrails.enabled, so its profile gets the proposed list (ADR-0038)."""
    from governed_inference_platform.console.server import MODULES

    description = next(m["description"] for m in MODULES if m["id"] == "guardrails")
    assert "models this profile configures" in description
    assert "gip init" in description and "guardrails.account_wide: true" in description
    assert not set("<>&`") & set(description)  # the card inserts it as HTML (console/static/index.html)
