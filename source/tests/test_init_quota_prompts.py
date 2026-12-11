# ABOUTME: Pins that gip init asks the quota limit questions only after Yes, on the OIDC path and on the
# ABOUTME: IAM Identity Center path alike, and that QUICK_START.md describes the wizard as it is built

"""Quota questions in gip init.

OIDC asks "Enable quota monitoring?" and IAM Identity Center asks "Enable quota enforcement?". On both paths
a Yes leads to the same limit questions and a No to none of them.
"""

import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import questionary

from governed_inference_platform.cli.commands.init import InitCommand

REPO = Path(__file__).resolve().parents[2]

QUESTION = {"oidc": "Enable quota monitoring?", "idc": "Enable quota enforcement?"}
LIMIT_QUESTIONS = [
    "How do you want to limit usage?",
    "Monthly budget per user (USD):",
    "Daily budget per user (USD, 0 for no daily cap):",
    "Daily limit enforcement:",
    "Monthly limit enforcement:",
    "Quota check interval (minutes):",
    "Enable sidecar bypass detection (CloudWatch metrics + SNS alerts)?",
]
TOKEN_QUESTIONS = [
    "Monthly token limit per user (in millions):",
    "Burst buffer percentage (5-25%):",
]


# What gip init saves for a new profile with quota off: the budget a Yes followed by Enter would save.
QUOTA_OFF_DEFAULTS = {"limit_type": "cost", "monthly_cost_limit": 50.0, "daily_cost_limit": 0.0}


class _Stop(Exception):
    pass


def _run_quota_step(auth_type: str, answer: bool, limit_type: str = "cost", saved_quota=None, saved_extra=None):
    """Drive gip init's monitoring step; return (questions asked after the quota question, saved quota section)."""
    progress = MagicMock()
    progress.get_last_step.return_value = "aws_complete"
    saved = {"auth_type": auth_type, "sso_enabled": auth_type == "oidc", "aws": {"region": "us-east-1"}}
    saved.update(saved_extra or {})
    if saved_quota is not None:
        saved["quota"] = saved_quota
    progress.get_saved_data.return_value = saved
    captured = {}

    def save_step(step, data=None, *a, **k):
        if step == "monitoring_complete":
            captured["config"] = json.loads(json.dumps(data))
            raise _Stop()

    progress.save_step.side_effect = save_step
    asked = []

    def confirm(message, *a, **k):
        text = str(message)
        asked.append(text)
        prompt = MagicMock()
        prompt.ask.return_value = text == "Enable monitoring?" or (text == QUESTION[auth_type] and answer)
        return prompt

    def select(message, *a, **k):
        text = str(message)
        asked.append(text)
        prompt = MagicMock()
        prompt.ask.return_value = {
            "Monitoring mode:": "sidecar",
            "How do you want to limit usage?": limit_type,
        }.get(text, k.get("default"))
        return prompt

    def text_prompt(message, *a, **k):
        text = str(message)
        asked.append(text)
        prompt = MagicMock()
        prompt.ask.return_value = k.get("default", "") or ""
        return prompt

    with (
        patch.object(questionary, "confirm", confirm),
        patch.object(questionary, "select", select),
        patch.object(questionary, "text", text_prompt),
    ):
        with pytest.raises(_Stop):
            InitCommand()._gather_configuration(progress)
    start = asked.index(QUESTION[auth_type])
    return asked[start + 1 :], captured["config"].get("quota")


def _run_monitoring_step(saved: dict, monitoring: bool = True, quota_answer: bool = True):
    """Drive the monitoring step from saved data, accepting every default; return (prompts with defaults, config)."""
    progress = MagicMock()
    progress.get_last_step.return_value = "aws_complete"
    progress.get_saved_data.return_value = json.loads(json.dumps(saved))
    captured = {}

    def save_step(step, data=None, *a, **k):
        if step == "monitoring_complete":
            captured["config"] = json.loads(json.dumps(data))
            raise _Stop()

    progress.save_step.side_effect = save_step
    asked = []

    def answer(kind):
        def prompt_for(message, *a, **k):
            text = str(message)
            asked.append((text, k.get("default")))
            prompt = MagicMock()
            if text == "Enable monitoring?":
                prompt.ask.return_value = monitoring
            elif text in QUESTION.values():
                prompt.ask.return_value = quota_answer
            elif text == "Monitoring mode:":
                prompt.ask.return_value = "sidecar"
            else:
                default = k.get("default")
                prompt.ask.return_value = default if default is not None else ("" if kind == "text" else False)
            return prompt

        return prompt_for

    with (
        patch.object(questionary, "confirm", answer("confirm")),
        patch.object(questionary, "select", answer("select")),
        patch.object(questionary, "text", answer("text")),
    ):
        with pytest.raises(_Stop):
            InitCommand()._gather_configuration(progress)
    return asked, captured["config"]


def _new_profile(auth_type: str) -> dict:
    """What gip init holds for a new profile when it reaches the monitoring step."""
    return {
        "auth_type": auth_type,
        "sso_enabled": auth_type == "oidc",
        "okta": {"domain": "idp.example.com", "client_id": "client-1"},
        "aws": {
            "region": "us-east-1",
            "identity_pool_name": "gip-probe",
            "allowed_bedrock_regions": ["us-east-1"],
            "stacks": {},
        },
    }


def _save_and_reload(config: dict) -> dict:
    """Save the wizard's answers as gip init does, then rebuild them as a re-run of gip init does.

    The rebuilt answers carry no sign-in type: a re-run asks "Select authentication method:" first. The drivers
    here start after that step, so the sign-in type is set back as choosing it again would set it."""
    InitCommand()._save_configuration(json.loads(json.dumps(config)), "probe")
    with patch.object(InitCommand, "_stack_exists", return_value=False):
        reloaded = InitCommand()._check_existing_deployment("probe")
    reloaded["auth_type"] = config["auth_type"]
    reloaded["sso_enabled"] = config["auth_type"] == "oidc"
    return reloaded


def _default_policy_of_saved_profile():
    """The default quota policy that gip deploy quota would create from the saved profile (DynamoDB mocked)."""
    from governed_inference_platform.cli.commands import deploy
    from governed_inference_platform.config import Config

    profile = Config.load().get_profile("probe")
    with (
        patch.object(deploy, "get_stack_outputs", return_value={"PoliciesTableName": "QuotaPolicies"}),
        patch("governed_inference_platform.quota_policies.QuotaPolicyManager") as manager_cls,
    ):
        deploy.DeployCommand()._create_default_quota_policy(profile, "gip-probe-quota", MagicMock())
    return profile, manager_cls.return_value.create_policy.call_args.kwargs


class TestQuotaOffThenOn:
    """A profile saved with quota off, then re-run with Yes and Enter on every question, gets the dollar budget."""

    @pytest.mark.parametrize("auth_type", ["oidc", "idc"])
    @pytest.mark.parametrize("monitoring", [True, False], ids=["quota-no", "monitoring-no"])
    def test_no_then_yes_offers_and_saves_the_dollar_budget(self, auth_type, monitoring):
        _, first = _run_monitoring_step(_new_profile(auth_type), monitoring=monitoring, quota_answer=False)
        assert not first.get("quota", {}).get("enabled")
        reloaded = _save_and_reload(first)
        asked, second = _run_monitoring_step(reloaded, monitoring=True, quota_answer=True)
        defaults = dict(asked)
        assert QUESTION[auth_type] in defaults, "the re-run asks the sign-in type's own quota question"
        assert defaults["How do you want to limit usage?"] == "cost"
        assert float(defaults["Monthly budget per user (USD):"]) == 50.0
        assert "Monthly token limit per user (in millions):" not in defaults
        assert second["quota"]["limit_type"] == "cost"
        assert second["quota"]["monthly_cost_limit"] == 50.0

        _save_and_reload(second)
        profile, policy = _default_policy_of_saved_profile()
        assert (profile.quota_monitoring_enabled, profile.quota_limit_type, profile.monthly_cost_limit) == (
            True,
            "cost",
            50.0,
        )
        assert policy["quota_mode"].value == "cost"
        assert policy["monthly_cost_limit"] == 50.0
        assert policy["monthly_token_limit"] == 0

    @pytest.mark.parametrize("auth_type", ["oidc", "idc"])
    @pytest.mark.parametrize("quota", [{"enabled": False}, None], ids=["quota-off", "no-quota-section"])
    def test_saving_quota_off_answers_records_the_budget(self, auth_type, quota):
        """The answers gip init holds after a No, saved and reloaded, give the budget at the next Yes."""
        answers = {**_new_profile(auth_type), "monitoring": {"enabled": True, "mode": "sidecar"}}
        if quota is not None:
            answers["quota"] = quota
        reloaded = _save_and_reload(answers)
        assert {k: reloaded["quota"][k] for k in QUOTA_OFF_DEFAULTS} == QUOTA_OFF_DEFAULTS
        asked, second = _run_monitoring_step(reloaded, quota_answer=True)
        assert QUESTION[auth_type] in dict(asked)
        assert dict(asked)["How do you want to limit usage?"] == "cost"
        assert second["quota"]["limit_type"] == "cost"

    @pytest.mark.parametrize("auth_type", ["oidc", "idc"])
    def test_saved_token_limit_from_an_earlier_yes_is_kept(self, auth_type):
        """A token limit chosen earlier survives a No and is offered, with its values, at the next Yes."""
        saved = {
            **_new_profile(auth_type),
            "monitoring": {"enabled": True, "mode": "sidecar"},
            "quota": {
                "enabled": True,
                "limit_type": "token",
                "monthly_limit": 500_000_000,
                "daily_limit": 20_000_000,
                "burst_buffer_percent": 15,
                "monthly_cost_limit": 0,
                "daily_cost_limit": 0,
            },
        }
        _, off = _run_monitoring_step(_save_and_reload(saved), quota_answer=False)
        assert off["quota"]["limit_type"] == "token"
        assert off["quota"]["monthly_limit"] == 500_000_000
        asked, on = _run_monitoring_step(_save_and_reload(off), quota_answer=True)
        defaults = dict(asked)
        assert QUESTION[auth_type] in defaults
        assert defaults["How do you want to limit usage?"] == "token"
        assert defaults["Monthly token limit per user (in millions):"] == "500"
        assert defaults["Burst buffer percentage (5-25%):"] == "15"
        assert on["quota"]["limit_type"] == "token"
        assert on["quota"]["monthly_limit"] == 500_000_000


def _deploy_plan_and_commands(profile) -> tuple[int, str]:
    """`gip deploy --show-commands` for a profile: the stacks it would deploy and each stack's parameters.

    CloudFormation is mocked to report no stack, and any other AWS call fails the test."""
    import botocore.client
    from cleo.testers.command_tester import CommandTester

    from governed_inference_platform.cli.commands.deploy import DeployCommand

    def no_aws(*a, **k):
        raise AssertionError(f"AWS call attempted: {a[1:]}")

    with (
        patch("governed_inference_platform.cli.commands.deploy.Config") as config_cls,
        patch("governed_inference_platform.cli.commands.deploy.CloudFormationManager") as cfn_cls,
        patch.object(botocore.client.BaseClient, "_make_api_call", no_aws),
    ):
        config_cls.load.return_value.get_profile.return_value = profile
        config_cls.load.return_value.active_profile = "probe"
        cfn_cls.return_value.get_stack_status.return_value = None
        tester = CommandTester(DeployCommand())
        printed = io.StringIO()  # deploy prints through rich, to stdout
        with redirect_stdout(printed):
            status = tester.execute("--show-commands")
    return status, printed.getvalue() + tester.io.fetch_output() + tester.io.fetch_error()


class TestQuotaOffChangesNoStack:
    """The limit type saved for a profile with quota off reaches no stack: the quota stack is the only one that reads
    it, and it is not deployed while quota is off."""

    @pytest.mark.parametrize("monitoring_mode", ["central", "sidecar"])
    @pytest.mark.parametrize("auth_type", ["oidc", "idc"])
    def test_saved_budget_and_old_token_fields_give_the_same_deploy(self, auth_type, monitoring_mode):
        from governed_inference_platform.config import Config, Profile

        _, first = _run_monitoring_step(_new_profile(auth_type), quota_answer=False)
        _save_and_reload(first)
        saved = Config.load().get_profile("probe").to_dict()
        assert (saved["quota_monitoring_enabled"], saved["quota_limit_type"], saved["monthly_cost_limit"]) == (
            False,
            "cost",
            50.0,
        )
        # The same profile as the previous release saved it after a No: token type, no budget.
        before = {**saved, "quota_limit_type": "token", "monthly_cost_limit": 0, "daily_cost_limit": 0}
        now = Profile.from_dict({**saved, "monitoring_mode": monitoring_mode})
        then = Profile.from_dict({**before, "monitoring_mode": monitoring_mode})

        status_now, out_now = _deploy_plan_and_commands(now)
        status_then, out_then = _deploy_plan_and_commands(then)
        assert (status_now, status_then) == (0, 0), out_now
        assert "--parameter-overrides" in out_now
        assert "Quota Monitoring" not in out_now
        assert out_now == out_then


class TestQuestionsFollowTheAnswer:
    @pytest.mark.parametrize("auth_type", ["oidc", "idc"])
    def test_no_asks_no_limit_question(self, auth_type):
        after, quota = _run_quota_step(auth_type, answer=False)
        assert not set(after) & set(LIMIT_QUESTIONS + TOKEN_QUESTIONS), after
        assert quota == {"enabled": False}

    @pytest.mark.parametrize("auth_type", ["oidc", "idc"])
    def test_yes_asks_the_limit_questions(self, auth_type):
        after, quota = _run_quota_step(auth_type, answer=True)
        assert [q for q in after if q in LIMIT_QUESTIONS] == LIMIT_QUESTIONS
        assert quota["enabled"] is True
        assert quota["limit_type"] == "cost"
        assert quota["monthly_cost_limit"] == 50.0
        assert quota["daily_cost_limit"] == 0.0
        assert quota["monthly_enforcement_mode"] == "block"
        assert quota["daily_enforcement_mode"] == "alert"
        assert quota["check_interval"] == 30

    @pytest.mark.parametrize("auth_type", ["oidc", "idc"])
    def test_yes_with_tokens_asks_the_token_questions(self, auth_type):
        after, quota = _run_quota_step(auth_type, answer=True, limit_type="token")
        assert [q for q in after if q in TOKEN_QUESTIONS] == TOKEN_QUESTIONS
        assert quota["limit_type"] == "token"
        assert quota["monthly_limit"] == 225_000_000

    @pytest.mark.parametrize("auth_type", ["oidc", "idc"])
    def test_no_keeps_saved_limits(self, auth_type):
        """A re-run that answers No turns quota off and leaves the saved limits as they were."""
        saved = {"enabled": True, "limit_type": "cost", "monthly_cost_limit": 75.0, "monthly_enforcement_mode": "alert"}
        _, quota = _run_quota_step(auth_type, answer=False, saved_quota=saved)
        assert quota == {**saved, "enabled": False}


class TestRecheckIntervalSaysWhenItRuns:
    """The re-check runs only when credential-process runs. With Session Files storage (credential_storage
    session, the default) an AWS SDK takes the profile's keys from ~/.aws/credentials, so a new Claude Code
    session does not run it (LIVE_VALIDATION.md, LV-20). The interval question says so on the OIDC path, where that
    storage choice exists; IAM Identity Center's credential-process checks on every run and keeps no file."""

    NOTE = "With Session Files storage, a new session uses the credentials in ~/.aws/credentials without running it"

    def _wizard_output(self, auth_type: str, storage=None) -> str:
        extra = {} if storage is None else {"credential_storage": storage}
        out = io.StringIO()
        with redirect_stdout(out):
            _run_quota_step(auth_type, answer=True, saved_extra=extra)
        return " ".join(out.getvalue().split())

    @pytest.mark.parametrize("storage", [None, "session"])
    def test_oidc_with_session_files_says_a_new_session_does_not_run_it(self, storage):
        text = self._wizard_output("oidc", storage)
        assert self.NOTE in text
        assert "0 = check each time credential-process runs" in text
        assert "check every request" not in text

    @pytest.mark.parametrize(("auth_type", "storage"), [("oidc", "keyring"), ("idc", None)])
    def test_no_note_where_a_new_session_runs_it(self, auth_type, storage):
        assert self.NOTE not in self._wizard_output(auth_type, storage)

    def test_quota_monitoring_names_each_storage_value(self):
        doc = (REPO / "assets" / "docs" / "QUOTA_MONITORING.md").read_text(encoding="utf-8")
        start = doc.index("### Periodic Quota Re-Check")
        section = " ".join(doc[start : doc.index("\n### ", start + 1)].split())
        assert "when a new session starts, or when" not in section
        assert "- **`keyring`:**" in section and "- **`session` (the default):**" in section
        assert "a new session uses the keys in the file without running credential-process" in section
        assert "that follows from the code and was not run" in section

    def test_quick_start_interval_answer_says_it(self):
        doc = " ".join((REPO / "QUICK_START.md").read_text(encoding="utf-8").split())
        assert "`0` = check every request" not in doc
        assert "with Session Files storage a new Claude Code session does not run it" in doc


class TestQuickStart:
    def _section(self) -> str:
        doc = (REPO / "QUICK_START.md").read_text(encoding="utf-8")
        start = doc.index("##### Quota Monitoring")
        return " ".join(doc[start : doc.index("##### Windows Build Support", start)].split())

    def test_describes_both_paths_as_built(self):
        section = self._section()
        assert "at present it asks them after a **No** as well" not in section
        assert "asks none of the questions" not in section
        assert "`Enable quota enforcement?`" in section
        assert "only after **Yes**" in section

    def test_tree_shows_no_questions_after_no(self):
        doc = (REPO / "QUICK_START.md").read_text(encoding="utf-8")
        start = doc.index("Enable quota monitoring?")
        tree = doc[start : doc.index("Enable Windows builds?", start)]
        assert "No → no quota questions" in tree
        assert "Enable quota enforcement?" in tree
