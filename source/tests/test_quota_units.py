# ABOUTME: Pins units on every limit gip quota prints, the unit-named limit flags and the token-override notice
# ABOUTME: Also pins that a cost-only block message prints no "/ 0 tokens" line in the Python and Go clients

"""Budget units in `gip quota` (tokens, or US dollars marked as an estimate).

Output format, used by set-user, set-group, set-default, show, list, usage and the import summary:
a token amount is "1,000 tokens"; a dollar amount is "$50.00 (estimate)"; token limits are labelled
"Monthly limit" / "Daily limit" and dollar limits "Monthly budget" / "Daily budget".
"""

import importlib.util
import io
import os
import sys
from contextlib import redirect_stderr
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import questionary
from cleo.testers.application_tester import ApplicationTester

from governed_inference_platform.cli import create_application
from governed_inference_platform.models import EnforcementMode, PolicyType, QuotaMode, QuotaPolicy
from governed_inference_platform.quota_policies import PolicyAlreadyExistsError

QUOTA = "governed_inference_platform.cli.commands.quota"
REPO = Path(__file__).resolve().parents[2]


def _flat(text: str) -> str:
    return " ".join(text.split())


def _cost_default(enabled=True, monthly=50.0, daily=0.0) -> QuotaPolicy:
    return QuotaPolicy(
        policy_type=PolicyType.DEFAULT,
        identifier="default",
        monthly_token_limit=0,
        quota_mode=QuotaMode.COST,
        monthly_cost_limit=monthly,
        daily_cost_limit=daily,
        enforcement_mode=EnforcementMode.BLOCK,
        enabled=enabled,
    )


def _token_default() -> QuotaPolicy:
    return QuotaPolicy(PolicyType.DEFAULT, "default", 225_000_000, enforcement_mode=EnforcementMode.BLOCK)


def _policy_from(kwargs) -> QuotaPolicy:
    return QuotaPolicy(
        policy_type=kwargs["policy_type"],
        identifier=kwargs["identifier"],
        monthly_token_limit=kwargs["monthly_token_limit"],
        quota_mode=kwargs["quota_mode"],
        daily_token_limit=kwargs.get("daily_token_limit"),
        monthly_cost_limit=kwargs.get("monthly_cost_limit"),
        daily_cost_limit=kwargs.get("daily_cost_limit"),
        enforcement_mode=kwargs["enforcement_mode"],
        daily_enforcement_mode=kwargs["daily_enforcement_mode"],
        enabled=kwargs["enabled"],
    )


def _manager(default=None, exists=False):
    """A manager whose create_policy echoes a real QuotaPolicy, and whose default policy is `default`."""
    manager = MagicMock()
    if exists:
        manager.create_policy.side_effect = PolicyAlreadyExistsError("exists")
        manager.update_policy.side_effect = lambda **kw: _policy_from(kw)
    else:
        manager.create_policy.side_effect = lambda **kw: _policy_from(kw)
    manager.get_policy.return_value = default
    return manager


def _run(command, manager, capsys, monkeypatch, answers=None, interactive=True):
    """Run a gip command with the quota table mocked; return (status, flattened output, prompts asked)."""
    monkeypatch.setenv("COLUMNS", "200")
    asked = []

    def fake_text(message, *a, **k):
        asked.append(str(message))
        prompt = MagicMock()
        prompt.ask.return_value = (answers or {}).get(str(message), "")
        return prompt

    config = MagicMock()
    profile = MagicMock()
    profile.aws_region = "us-east-1"
    profile.enable_finegrained_quotas = True
    config.active_profile = "default"
    config.get_profile.return_value = profile
    with (
        patch(f"{QUOTA}.Config") as config_cls,
        patch(f"{QUOTA}._get_quota_manager", return_value=manager),
        patch(f"{QUOTA}._is_interactive", return_value=interactive, create=True),
        patch.object(questionary, "text", fake_text),
    ):
        config_cls.load.return_value = config
        tester = ApplicationTester(create_application())
        tester.execute(command)
    out = capsys.readouterr().out + tester.io.fetch_output() + tester.io.fetch_error()
    return tester.status_code, _flat(out), asked


def _help_lines(command_line: str) -> list[str]:
    tester = ApplicationTester(create_application())
    tester.execute(command_line)
    return tester.io.fetch_output().splitlines()


def _kwargs(manager) -> dict:
    call = manager.update_policy.call_args or manager.create_policy.call_args
    return {k: (v.value if hasattr(v, "value") else v) for k, v in call.kwargs.items()}


# --- the post's command and the old flags keep their meaning ---------------------------------------------


class TestPostCommand:
    def test_stores_a_1000_token_blocking_monthly_limit(self, capsys, monkeypatch):
        manager = _manager()
        status, out, asked = _run(
            "quota set-user alice@example.com --monthly-limit 1K --enforcement block", manager, capsys, monkeypatch
        )
        assert status == 0, out
        assert asked == []
        kw = _kwargs(manager)
        assert kw["monthly_token_limit"] == 1000
        assert kw["quota_mode"] == "token"
        assert kw["enforcement_mode"] == "block"
        assert kw["daily_token_limit"] is None
        assert kw["monthly_cost_limit"] is None and kw["daily_cost_limit"] is None
        assert "Monthly limit: 1,000 tokens" in out
        assert "Enforcement: block (monthly), alert (daily)" in out


OLD_FLAGS = [
    ("--monthly-limit 300M", {"monthly_token_limit": 300_000_000, "quota_mode": "token", "monthly_cost_limit": None}),
    ("-m 1K -e block", {"monthly_token_limit": 1000, "quota_mode": "token", "enforcement_mode": "block"}),
    (
        "--monthly-limit 300M --daily-limit 15M",
        {"monthly_token_limit": 300_000_000, "daily_token_limit": 15_000_000, "quota_mode": "token"},
    ),
    (
        "--budget 50",
        {"monthly_token_limit": 0, "daily_token_limit": 0, "quota_mode": "cost", "monthly_cost_limit": 50.0},
    ),
    ("-b 50", {"monthly_token_limit": 0, "quota_mode": "cost", "monthly_cost_limit": 50.0, "daily_cost_limit": 0.0}),
    ("--monthly-cost-limit 50", {"monthly_token_limit": 0, "quota_mode": "cost", "monthly_cost_limit": 50.0}),
    ("--daily-budget 10", {"monthly_token_limit": 0, "quota_mode": "cost", "daily_cost_limit": 10.0}),
    ("--daily-cost-limit 10", {"monthly_token_limit": 0, "quota_mode": "cost", "daily_cost_limit": 10.0}),
    (
        "--monthly-limit 1B --budget 50",
        {"monthly_token_limit": 1_000_000_000, "quota_mode": "cost", "monthly_cost_limit": 50.0},
    ),
    ("--budget 50 --monthly-cost-limit 60", {"monthly_cost_limit": 50.0}),
]


class TestOldFlagsKeepTheirMeaning:
    @pytest.mark.parametrize("target", ["set-user alice@example.com", "set-group engineering", "set-default"])
    @pytest.mark.parametrize("flags,expected", OLD_FLAGS)
    def test_old_flag(self, target, flags, expected, capsys, monkeypatch):
        manager = _manager()
        status, out, asked = _run(f"quota {target} {flags}", manager, capsys, monkeypatch)
        assert status == 0, out
        assert asked == []
        kw = _kwargs(manager)
        for key, value in expected.items():
            assert kw[key] == value, (key, kw)


ALIASES = [
    ("--monthly-tokens 1K", "--monthly-limit 1K"),
    ("--monthly-tokens 300M --daily-tokens 15M", "--monthly-limit 300M --daily-limit 15M"),
    ("--monthly-usd 50", "--budget 50"),
    ("--monthly-usd 50 --daily-usd 10", "--budget 50 --daily-budget 10"),
    ("--daily-usd 10", "--daily-budget 10"),
    ("--monthly-tokens 1B --monthly-usd 50", "--monthly-limit 1B --budget 50"),
]


class TestUnitNamedAliases:
    @pytest.mark.parametrize(
        "target",
        [
            "set-user alice@example.com",
            "set-group engineering",
            "set alice@example.com",
            "set --group engineering",
            "set --default",
        ],
    )
    @pytest.mark.parametrize("new,old", ALIASES)
    def test_alias_writes_what_the_old_flag_writes(self, target, new, old, capsys, monkeypatch):
        with_new, with_old = _manager(), _manager()
        status_new, out_new, _ = _run(f"quota {target} {new}", with_new, capsys, monkeypatch)
        status_old, out_old, _ = _run(f"quota {target} {old}", with_old, capsys, monkeypatch)
        assert status_old == 0, out_old
        assert status_new == 0, out_new
        assert _kwargs(with_new) == _kwargs(with_old)

    @pytest.mark.parametrize("command", ["quota set", "quota set-user", "quota set-group"])
    def test_help_lists_the_aliases(self, command, capsys, monkeypatch):
        _, out, _ = _run(f"{command} --help", MagicMock(), capsys, monkeypatch)
        for name in ("--monthly-tokens", "--monthly-usd", "--daily-tokens", "--daily-usd"):
            assert name in out, name

    @pytest.mark.parametrize(
        "flags",
        [
            "--monthly-limit 1K --monthly-tokens 2K",
            "--budget 50 --monthly-usd 60",
            "--monthly-cost-limit 50 --monthly-usd 50",
            "--daily-limit 1M --daily-tokens 2M --monthly-limit 1B",
            "--daily-budget 5 --daily-usd 10",
        ],
    )
    def test_alias_with_its_old_flag_is_refused(self, flags, capsys, monkeypatch):
        manager = _manager()
        status, out, _ = _run(f"quota set-user alice@example.com {flags}", manager, capsys, monkeypatch)
        assert status == 1
        assert "give one of them" in out
        manager.create_policy.assert_not_called()


# --- every limit in help and output carries its unit -------------------------------------------------------

LIMIT_OPTIONS = (
    "--monthly-limit",
    "--daily-limit",
    "--monthly-cost-limit",
    "--daily-cost-limit",
    "--budget",
    "--daily-budget",
    "--monthly-tokens",
    "--daily-tokens",
    "--monthly-usd",
    "--daily-usd",
)


class TestHelpUnits:
    @pytest.mark.parametrize("command", ["quota set", "quota set-user", "quota set-group", "quota set-default"])
    def test_every_limit_option_names_its_unit(self, command, capsys, monkeypatch):
        monkeypatch.setenv("COLUMNS", "200")
        lines = _help_lines(f"{command} --help")
        for name in LIMIT_OPTIONS:
            line = next((ln for ln in lines if f"{name}=" in ln), None)
            assert line is not None, f"{command} has no {name}"
            description = line.split("  ")[-1]
            assert "tokens" in description or ("USD" in description and "estimate" in description), line


class TestSetOutputUnits:
    @pytest.mark.parametrize(
        "target,created",
        [
            ("set-user alice@example.com", "Created user quota policy for alice@example.com"),
            ("set-group engineering", "Created group quota policy for 'engineering'"),
            ("set-default", "Created default quota policy"),
        ],
    )
    def test_token_limits(self, target, created, capsys, monkeypatch):
        status, out, _ = _run(f"quota {target} --monthly-limit 300M --daily-limit 15M", _manager(), capsys, monkeypatch)
        assert status == 0, out
        assert created in out
        assert "Monthly limit: 300,000,000 tokens" in out
        assert "Daily limit: 15,000,000 tokens" in out
        assert "300.0M" not in out and "15.0M" not in out

    @pytest.mark.parametrize("target", ["set-user alice@example.com", "set-group engineering", "set-default"])
    def test_dollar_limits(self, target, capsys, monkeypatch):
        status, out, _ = _run(f"quota {target} --budget 50 --daily-budget 10", _manager(), capsys, monkeypatch)
        assert status == 0, out
        assert "Monthly budget: $50.00 (estimate)" in out
        assert "Daily budget: $10.00 (estimate)" in out
        assert "Monthly limit: 0" not in out
        assert "cost limit" not in out

    @pytest.mark.parametrize("target", ["set-user alice@example.com", "set-group engineering", "set-default"])
    def test_update_prints_the_same_format(self, target, capsys, monkeypatch):
        status, out, _ = _run(f"quota {target} --monthly-limit 1K", _manager(exists=True), capsys, monkeypatch)
        assert status == 0, out
        assert "Updated existing" in out
        assert "Monthly limit: 1,000 tokens" in out

    def test_update_shows_a_budget_the_policy_keeps(self, capsys, monkeypatch):
        """A token update leaves a stored dollar budget in place, and the output says so."""
        manager = _manager(exists=True)
        manager.update_policy.side_effect = lambda **kw: QuotaPolicy(
            PolicyType.USER, "alice@example.com", 1000, monthly_cost_limit=50.0, daily_cost_limit=0.0
        )
        status, out, _ = _run("quota set-user alice@example.com --monthly-limit 1K", manager, capsys, monkeypatch)
        assert status == 0, out
        assert "Monthly limit: 1,000 tokens" in out
        assert "Monthly budget: $50.00 (estimate)" in out


class TestReadOutputUnits:
    def test_show_cost_policy(self, capsys, monkeypatch):
        manager = MagicMock()
        manager.resolve_quota_for_user.return_value = _cost_default(daily=5.0)
        status, out, _ = _run("quota show bob@example.com", manager, capsys, monkeypatch)
        assert status == 0, out
        assert "Monthly budget $50.00 (estimate)" in out
        assert "Daily budget $5.00 (estimate)" in out
        assert "Monthly Token Limit 0" not in out
        assert "Warning (80%) 0" not in out

    def test_show_token_policy(self, capsys, monkeypatch):
        manager = MagicMock()
        manager.resolve_quota_for_user.return_value = QuotaPolicy(PolicyType.USER, "alice@example.com", 1000)
        status, out, _ = _run("quota show alice@example.com", manager, capsys, monkeypatch)
        assert status == 0, out
        assert "Monthly limit 1,000 tokens" in out
        assert "Warning (80%) 800 tokens" in out
        assert "Critical (90%) 900 tokens" in out

    def test_list(self, capsys, monkeypatch):
        manager = MagicMock()
        manager.list_policies.return_value = [
            _cost_default(),
            QuotaPolicy(PolicyType.USER, "alice@example.com", 1000, daily_token_limit=100),
        ]
        status, out, _ = _run("quota list", manager, capsys, monkeypatch)
        assert status == 0, out
        assert "$50.00 (estimate)" in out
        assert "1,000 tokens" in out
        assert "100 tokens" in out
        assert "1.0K" not in out

    def test_usage_cost_policy(self, capsys, monkeypatch):
        manager = MagicMock()
        manager.get_usage_summary.return_value = {
            "unlimited": False,
            "policy_type": "default",
            "policy_identifier": "default",
            "enforcement_mode": "block",
            "monthly_tokens": 1_234_567,
            "monthly_token_limit": 0,
            "monthly_token_pct": 0.0,
            "daily_tokens": 0,
            "daily_token_limit": None,
            "daily_token_pct": 0.0,
        }
        manager.table.get_item.return_value = {"Item": {"monthly_cost_limit": Decimal("50"), "daily_cost_limit": 0}}
        usage = {"total_tokens": 1_234_567, "daily_tokens": 0, "estimated_cost": "1.25", "daily_cost_usd": "0"}
        with patch(f"{QUOTA}.QuotaUsageCommand._get_user_usage", return_value=usage):
            status, out, _ = _run("quota usage bob@example.com", manager, capsys, monkeypatch)
        assert status == 0, out
        assert "Monthly budget $1.25 (estimate) $50.00 (estimate)" in out
        assert "Monthly tokens 1,234,567 tokens none —" in out

    def test_import_summary(self, capsys):
        from governed_inference_platform.cli.commands.quota import QuotaImportCommand

        console = MagicMock()
        results = {
            "details": [
                {"action": "create", "type": "user", "identifier": "a@example.com", "monthly_limit": "300M"},
                {"action": "update", "type": "group", "identifier": "eng", "monthly_limit": "1.5B"},
                # What the import code reports for a 1,234,567-token limit: rounded, so it must not be expanded.
                {"action": "create", "type": "user", "identifier": "b@example.com", "monthly_limit": "1.2M"},
                {"action": "create", "type": "user", "identifier": "c@example.com", "monthly_limit": "0"},
            ],
            "errors": [],
            "created": 1,
            "updated": 1,
            "skipped": 0,
        }
        QuotaImportCommand()._display_results(console, results, dry_run=False)
        printed = _flat(" ".join(str(c.args[0]) for c in console.print.call_args_list if c.args))
        assert "a@example.com (user) - monthly limit 300M tokens" in printed
        assert "eng (group) - monthly limit 1.5B tokens" in printed
        assert "b@example.com (user) - monthly limit 1.2M tokens" in printed
        assert "1,200,000" not in printed
        # A cost-only policy has no token limit to name.
        assert "c@example.com (user)[/green]" in printed

    def test_import_summary_of_a_limit_that_is_not_round(self):
        """End to end through the import code: a 1,234,567-token limit is not shown as 1,200,000 tokens."""
        from governed_inference_platform.cli.commands.quota import QuotaImportCommand
        from governed_inference_platform.quota_policies import QuotaPolicyManager

        manager = QuotaPolicyManager.__new__(QuotaPolicyManager)
        with patch.object(QuotaPolicyManager, "get_policy", return_value=None):
            results = manager.bulk_import_policies(
                policies=[{"type": "user", "identifier": "a@example.com", "monthly_token_limit": "1234567"}],
                dry_run=True,
            )
        console = MagicMock()
        QuotaImportCommand()._display_results(console, results, dry_run=True)
        printed = _flat(" ".join(str(c.args[0]) for c in console.print.call_args_list if c.args))
        assert "a@example.com (user) - monthly limit 1.2M tokens" in printed, printed
        assert "1,200,000" not in printed

    @pytest.mark.parametrize(
        "dry_run,create,update", [(True, "Would create:", "Would update:"), (False, "Created:", "Updated:")]
    )
    def test_import_verbs(self, dry_run, create, update):
        from governed_inference_platform.cli.commands.quota import QuotaImportCommand

        console = MagicMock()
        results = {
            "details": [
                {"action": "create", "type": "user", "identifier": "a@example.com", "monthly_limit": "300M"},
                {"action": "update", "type": "group", "identifier": "eng", "monthly_limit": "0"},
            ],
            "errors": [],
            "created": 1,
            "updated": 1,
            "skipped": 0,
        }
        QuotaImportCommand()._display_results(console, results, dry_run=dry_run)
        printed = _flat(" ".join(str(c.args[0]) for c in console.print.call_args_list if c.args))
        assert f"✓ {create} a@example.com (user)" in printed, printed
        assert f"✓ {update} eng (group)" in printed, printed
        assert "Would Created" not in printed and "Would Updated" not in printed


# --- a token limit over a dollar default says what it replaces and how to go back -------------------------


class TestTokenOverrideNotice:
    def test_user_notice(self, capsys, monkeypatch):
        status, out, _ = _run(
            "quota set-user alice@example.com --monthly-limit 1K --enforcement block",
            _manager(default=_cost_default()),
            capsys,
            monkeypatch,
        )
        assert status == 0, out
        assert "Note: the default policy is a dollar budget (monthly budget $50.00 (estimate))." in out
        assert "replaces it for alice@example.com only" in out
        assert "gip quota delete user alice@example.com" in out

    def test_group_notice(self, capsys, monkeypatch):
        status, out, _ = _run(
            "quota set-group engineering --monthly-tokens 400M", _manager(default=_cost_default()), capsys, monkeypatch
        )
        assert status == 0, out
        assert "replaces it for members of group 'engineering' only" in out
        assert "gip quota delete group engineering" in out

    @pytest.mark.parametrize(
        "command,revert",
        [
            (
                "quota set-user alice@example.com --monthly-limit 1K --daily-budget 5",
                "gip quota delete user alice@example.com",
            ),
            ("quota set-group engineering --monthly-tokens 400M --daily-usd 5", "gip quota delete group engineering"),
        ],
    )
    @pytest.mark.parametrize("exists", [False, True], ids=["create", "update"])
    def test_notice_when_the_token_limit_comes_with_a_daily_budget(self, command, revert, exists, capsys, monkeypatch):
        """A daily dollar budget alongside the token limit still replaces the default's monthly budget."""
        status, out, _ = _run(command, _manager(default=_cost_default(), exists=exists), capsys, monkeypatch)
        assert status == 0, out
        assert "Note: the default policy is a dollar budget (monthly budget $50.00 (estimate))." in out
        assert revert in out

    @pytest.mark.parametrize(
        "command,revert",
        [
            (
                "quota set-user alice@example.com --monthly-limit 1K --profile prod",
                "run: gip quota delete user alice@example.com --profile prod",
            ),
            (
                "quota set-group engineering --monthly-tokens 400M --profile prod",
                "run: gip quota delete group engineering --profile prod",
            ),
            ("quota set-group 'Data Science' --monthly-tokens 400M", "run: gip quota delete group 'Data Science'"),
        ],
    )
    def test_revert_command_runs_as_printed(self, command, revert, capsys, monkeypatch):
        """The revert command keeps --profile when it was given, and quotes a name with a space."""
        status, out, _ = _run(command, _manager(default=_cost_default()), capsys, monkeypatch)
        assert status == 0, out
        assert revert in out, out

    def test_notice_on_update_too(self, capsys, monkeypatch):
        manager = _manager(default=_cost_default(), exists=True)
        status, out, _ = _run("quota set-user alice@example.com --monthly-limit 1K", manager, capsys, monkeypatch)
        assert status == 0, out
        assert "gip quota delete user alice@example.com" in out

    @pytest.mark.parametrize(
        "command,default",
        [
            ("quota set-user alice@example.com --monthly-limit 1K", _token_default()),
            ("quota set-user alice@example.com --monthly-limit 1K", None),
            ("quota set-user alice@example.com --monthly-limit 1K", _cost_default(enabled=False)),
            ("quota set-user alice@example.com --budget 1", _cost_default()),
            ("quota set-user alice@example.com --monthly-limit 1K --budget 1", _cost_default()),
            ("quota set-user alice@example.com --monthly-limit 1K --disabled", _cost_default()),
            ("quota set-default --monthly-limit 1K", _cost_default()),
        ],
    )
    def test_no_notice(self, command, default, capsys, monkeypatch):
        status, out, _ = _run(command, _manager(default=default), capsys, monkeypatch)
        assert status == 0, out
        assert "gip quota delete" not in out
        assert "replaces it" not in out


# --- a daily token limit alone never asks for dollars; a cost-only block prints no "/ 0 tokens" -----------


class TestDailyTokenLimitAlone:
    @pytest.mark.parametrize("flag", ["--daily-limit 15M", "--daily-tokens 15M"])
    def test_no_dollar_prompt(self, flag, capsys, monkeypatch):
        manager = _manager()
        status, out, asked = _run(f"quota set-user alice@example.com {flag}", manager, capsys, monkeypatch)
        assert asked == [], "a token flag must not open the dollar prompt"
        assert status == 1
        assert "--monthly-tokens" in out
        manager.create_policy.assert_not_called()

    def test_no_flags_without_a_terminal_does_not_prompt(self, capsys, monkeypatch):
        manager = _manager()
        status, out, asked = _run("quota set-user alice@example.com", manager, capsys, monkeypatch, interactive=False)
        assert asked == []
        assert status == 1
        assert "--monthly-usd" in out
        manager.create_policy.assert_not_called()

    def test_no_flags_in_a_terminal_still_asks_for_a_budget(self, capsys, monkeypatch):
        manager = _manager()
        status, out, asked = _run(
            "quota set-user alice@example.com",
            manager,
            capsys,
            monkeypatch,
            answers={"Monthly budget per user (USD):": "50"},
        )
        assert status == 0, out
        assert asked[0] == "Monthly budget per user (USD):"
        kw = _kwargs(manager)
        assert kw["quota_mode"] == "cost" and kw["monthly_cost_limit"] == 50.0
        assert "Monthly budget: $50.00 (estimate)" in out


def _load_quota_check():
    env = {
        "ENABLE_FINEGRAINED_QUOTAS": "true",
        "MONTHLY_TOKEN_LIMIT": "0",
        "MONTHLY_COST_LIMIT_USD": "0",
        "DAILY_COST_LIMIT_USD": "0",
    }
    saved = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        path = REPO / "deployment/infrastructure/lambda-functions/quota_check/index.py"
        spec = importlib.util.spec_from_file_location("quota_check_units", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    return module


COST_POLICY = {
    "policy_type": "user",
    "identifier": "alice@example.com",
    "quota_mode": "cost",
    "monthly_token_limit": 0,
    "daily_token_limit": None,
    "monthly_cost_limit": 1.0,
    "daily_cost_limit": 0.0,
    "enforcement_mode": "block",
    "daily_enforcement_mode": "alert",
}
USAGE = {"total_tokens": 1_234_567, "daily_tokens": 1000, "estimated_cost": 1.25, "daily_cost_usd": 0.1}


@pytest.fixture(scope="module")
def cost_block_body():
    return _load_quota_check()._limit_denial(COST_POLICY, USAGE)


def _provider():
    sys.path.insert(0, str(REPO / "source"))
    from credential_provider.__main__ import MultiProviderAuth

    provider = MagicMock(spec=MultiProviderAuth)
    provider.redirect_port = 8400
    for name in ("_handle_quota_blocked", "_handle_quota_warning", "_show_quota_browser_notification"):
        setattr(provider, name, getattr(MultiProviderAuth, name).__get__(provider, MultiProviderAuth))
    return provider


def _served_page(provider, quota_result, is_blocked):
    """Run the real browser-notification path with the HTTP server and browser replaced; return the HTML."""
    page = {}

    class FakeServer:
        def __init__(self, address, handler):
            self.handler = handler

        def handle_request(self):
            handler = self.handler.__new__(self.handler)
            handler.wfile = io.BytesIO()
            handler.send_response = lambda *a: None
            handler.send_header = lambda *a: None
            handler.end_headers = lambda: None
            handler.do_GET()
            page["html"] = handler.wfile.getvalue().decode()

        def server_close(self):
            pass

    with (
        patch("credential_provider.__main__.HTTPServer", FakeServer),
        patch("credential_provider.__main__.webbrowser.open"),
    ):
        provider._show_quota_browser_notification(quota_result, is_blocked=is_blocked)
    return page["html"]


def _over_the_wire(body: dict) -> dict:
    """A quota response body as the client receives it: through the Lambda's build_response (DecimalEncoder)."""
    import json

    return json.loads(_load_quota_check().build_response(200, body)["body"])


# A token policy and usage as DynamoDB returns them: numbers are Decimal.
TOKEN_POLICY = {
    "policy_type": "user",
    "identifier": "alice@example.com",
    "quota_mode": "token",
    "monthly_token_limit": Decimal("1000000"),
    "daily_token_limit": Decimal("2000000"),
    "monthly_cost_limit": Decimal("0"),
    "daily_cost_limit": Decimal("0"),
    "enforcement_mode": "block",
    "daily_enforcement_mode": "alert",
}


class TestRealQuotaResponse:
    """The client prints the token limits of a response built by the Lambda's own code, as Go does."""

    def test_block_message(self):
        usage = {"total_tokens": Decimal("1234567"), "daily_tokens": Decimal("1000000"), "estimated_cost": Decimal("1")}
        body = _over_the_wire(_load_quota_check()._limit_denial(TOKEN_POLICY, usage))
        assert body["usage"]["monthly_limit"] == 1_000_000 and isinstance(body["usage"]["monthly_limit"], float)
        provider = _provider()
        provider._show_quota_browser_notification = MagicMock()
        err = io.StringIO()
        with redirect_stderr(err):
            assert provider._handle_quota_blocked(body) == 1
        text = err.getvalue()
        assert "Monthly: 1,234,567 / 1,000,000 tokens (123.5%)" in text, text
        assert "Daily: 1,000,000 / 2,000,000 tokens (50.0%)" in text, text
        assert ".0 tokens" not in text

    def test_warning(self):
        lambda_module = _load_quota_check()
        usage = {"total_tokens": Decimal("950000"), "daily_tokens": Decimal("1700000")}
        body = _over_the_wire({"allowed": True, "usage": lambda_module.build_usage_summary(usage, TOKEN_POLICY)})
        provider = _provider()
        provider._show_quota_browser_notification = MagicMock()
        err = io.StringIO()
        with redirect_stderr(err):
            provider._handle_quota_warning(body)
        text = err.getvalue()
        assert "Monthly: 950,000 / 1,000,000 tokens (95.0%)" in text, text
        assert "Daily: 1,700,000 / 2,000,000 tokens (85.0%)" in text, text
        assert ".0 tokens" not in text


class TestBlockMessageWithoutTokenLimit:
    def test_quota_api_response_is_unchanged(self, cost_block_body):
        """The API contract stays as it is: the summary still carries monthly_limit 0 for a cost-only policy."""
        assert cost_block_body["reason"] == "monthly_cost_exceeded"
        assert cost_block_body["usage"] == {
            "monthly_tokens": 1_234_567,
            "monthly_limit": 0,
            "monthly_percent": 0,
            "daily_tokens": 1000,
        }
        assert cost_block_body["message"].startswith("Monthly spend limit exceeded: $1.25 / $1.00")

    def test_python_block_message(self, cost_block_body):
        provider = _provider()
        provider._show_quota_browser_notification = MagicMock()
        err = io.StringIO()
        with redirect_stderr(err):
            assert provider._handle_quota_blocked(cost_block_body) == 1
        text = err.getvalue()
        assert "Monthly spend limit exceeded: $1.25 / $1.00" in text
        assert "/ 0 tokens" not in text
        assert "Current Usage:" not in text

    def test_python_block_message_keeps_a_token_line(self):
        body = {
            "allowed": False,
            "reason": "monthly_exceeded",
            "message": "Monthly quota exceeded",
            "usage": {"monthly_tokens": 1234, "monthly_limit": 1000, "monthly_percent": 123.4, "daily_tokens": 0},
            "policy": {"type": "user", "identifier": "alice@example.com"},
        }
        provider = _provider()
        provider._show_quota_browser_notification = MagicMock()
        err = io.StringIO()
        with redirect_stderr(err):
            provider._handle_quota_blocked(body)
        assert "Current Usage:" in err.getvalue()
        assert "Monthly: 1,234 / 1,000 tokens (123.4%)" in err.getvalue()

    def test_python_warning(self):
        result = {
            "allowed": True,
            "usage": {
                "monthly_tokens": 5000,
                "monthly_limit": 0,
                "monthly_percent": 0,
                "daily_tokens": 1_700_000,
                "daily_limit": 2_000_000,
                "daily_percent": 85.0,
            },
        }
        provider = _provider()
        provider._show_quota_browser_notification = MagicMock()
        err = io.StringIO()
        with redirect_stderr(err):
            provider._handle_quota_warning(result)
        assert "/ 0 tokens" not in err.getvalue()
        assert "Daily: 1,700,000 / 2,000,000 tokens (85.0%)" in err.getvalue()

    def test_python_browser_page(self, cost_block_body, monkeypatch):
        monkeypatch.delenv("GIP_NO_BROWSER_NOTIFICATION", raising=False)
        html = _served_page(_provider(), cost_block_body, is_blocked=True)
        assert "Monthly spend limit exceeded" in html
        assert "Monthly Usage" not in html
        assert "/ 0 (" not in html

    def test_python_browser_page_keeps_a_token_section(self, monkeypatch):
        result = {"message": "", "usage": {"monthly_tokens": 900, "monthly_limit": 1000, "monthly_percent": 90.0}}
        html = _served_page(_provider(), result, is_blocked=False)
        assert "Monthly Usage" in html
        assert "900 / 1.0K (90.0%)" in html


# --- the limits gip deploy and the gip init review print, in the same format -------------------------------

COST_SETTINGS = {"limit_type": "cost", "monthly_usd": 50.0, "daily_usd": 0.0, "monthly_tokens": 0, "daily_tokens": 0}
COST_DAILY_SETTINGS = {**COST_SETTINGS, "daily_usd": 5.0}
TOKEN_SETTINGS = {
    "limit_type": "token",
    "monthly_usd": 0,
    "daily_usd": 0,
    "monthly_tokens": 225_000_000,
    "daily_tokens": 8_250_000,
}
LIMIT_CASES = [
    (COST_SETTINGS, ["Monthly budget: $50.00 (estimate)"], ["tokens", "Daily"]),
    (COST_DAILY_SETTINGS, ["Monthly budget: $50.00 (estimate)", "Daily budget: $5.00 (estimate)"], ["tokens"]),
    (TOKEN_SETTINGS, ["Monthly limit: 225,000,000 tokens", "Daily limit: 8,250,000 tokens"], ["$"]),
]
LIMIT_IDS = ["dollar-budget", "dollar-budget-and-daily", "token-limit"]


def _deployed_profile(settings, **extra):
    from governed_inference_platform.config import Profile

    return Profile.from_dict(
        {
            **extra,
            "name": "probe",
            "provider_domain": "idp.example.com",
            "client_id": "client-1",
            "credential_storage": "session",
            "aws_region": "us-east-1",
            "identity_pool_name": "gip-probe",
            "provider_type": "okta",
            "monitoring_enabled": True,
            "monitoring_mode": "sidecar",
            "quota_monitoring_enabled": True,
            "quota_limit_type": settings["limit_type"],
            "monthly_cost_limit": settings["monthly_usd"],
            "daily_cost_limit": settings["daily_usd"],
            "monthly_token_limit": settings["monthly_tokens"],
            "daily_token_limit": settings["daily_tokens"] or None,
            "monthly_enforcement_mode": "block",
            "daily_enforcement_mode": "alert",
        }
    )


def _deploy_outputs_text(profile) -> str:
    """What gip deploy prints about the quota stack after a deploy (stack outputs mocked)."""
    from rich.console import Console

    from governed_inference_platform.cli.commands import deploy

    quota_outputs = {
        "QuotaCheckApiEndpoint": "https://quota.example.com",
        "QuotaAlertTopicArn": "arn:aws:sns:us-east-1:111122223333:alerts",
        "QuotaTableName": "UserQuotaMetrics",
        "PoliciesTableName": "QuotaPolicies",
    }
    printed = io.StringIO()
    with patch.object(
        deploy, "get_stack_outputs", side_effect=lambda name, region: quota_outputs if name.endswith("-quota") else {}
    ):
        deploy.DeployCommand()._show_stack_outputs(profile, Console(file=printed, width=200), MagicMock())
    text = printed.getvalue()
    return text[text.index("Quota Monitoring Stack:") :]


def _init_review_text(settings, capsys, monkeypatch) -> str:
    """The Quota Monitoring row of the gip init review screen."""
    from governed_inference_platform.cli.commands.init import InitCommand

    monkeypatch.setenv("COLUMNS", "200")
    config = {
        "auth_type": "oidc",
        "okta": {"domain": "idp.example.com", "client_id": "client-1"},
        "credential_storage": "session",
        "aws": {"region": "us-east-1", "identity_pool_name": "gip-probe", "allowed_bedrock_regions": ["us-east-1"]},
        "monitoring": {"enabled": True, "mode": "sidecar"},
        "quota": {
            "enabled": True,
            "limit_type": settings["limit_type"],
            "monthly_cost_limit": settings["monthly_usd"],
            "daily_cost_limit": settings["daily_usd"],
            "monthly_limit": settings["monthly_tokens"],
            "daily_limit": settings["daily_tokens"],
            "monthly_enforcement_mode": "block",
            "daily_enforcement_mode": "alert",
            "check_interval": 30,
        },
    }
    InitCommand()._review_configuration(config)
    out = capsys.readouterr().out
    rows = out[out.index("Quota Monitoring") : out.index("Athena SQL Pipeline")]
    return _flat(rows.replace("│", " "))


class TestLimitsOutsideGipQuota:
    """gip deploy and the gip init review name the limit in force, in gip quota's format."""

    @pytest.mark.parametrize("settings,present,absent", LIMIT_CASES, ids=LIMIT_IDS)
    def test_deploy_outputs(self, settings, present, absent):
        text = _flat(_deploy_outputs_text(_deployed_profile(settings)))
        for line in present:
            assert f"• {line}" in text, text
        for word in absent:
            assert word not in text.split("Policies Table:")[1], text
        assert "• Enforcement: block (monthly), alert (daily)" in text, text

    @pytest.mark.parametrize("finegrained", [True, False], ids=["fine-grained-on", "fine-grained-off"])
    def test_deploy_outputs_say_the_limits_are_the_profiles_default(self, finegrained):
        """The rows are the profile's. With fine-grained quota policies, gip deploy keeps a default policy that
        exists, so after gip quota set-default they are not the ones in force: the summary names the command that
        shows the policy in force. Without fine-grained policies the quota check does not read that stored policy
        and gip quota set-default is refused, so the command is not named there. No extra AWS call is made."""
        profile = _deployed_profile(COST_SETTINGS, enable_finegrained_quotas=finegrained)
        with (
            patch("governed_inference_platform.quota_policies.QuotaPolicyManager", side_effect=AssertionError),
            patch("boto3.client", side_effect=AssertionError),
        ):
            text = _flat(_deploy_outputs_text(profile))
        heading = "• Default policy, as the profile sets it:"
        assert heading in text, text
        rows = text[text.index(heading) :]
        assert rows.index("Monthly budget: $50.00 (estimate)") < rows.index("Enforcement: block (monthly)"), text
        if finegrained:
            assert "gip quota list --type default --profile probe" in rows, text
            assert "already exists" in rows and "gip quota set-default" in rows, text
        else:
            assert "gip quota list" not in rows, text

    @pytest.mark.parametrize("settings,present,absent", LIMIT_CASES, ids=LIMIT_IDS)
    def test_init_review(self, settings, present, absent, capsys, monkeypatch):
        text = _init_review_text(settings, capsys, monkeypatch)
        assert text.startswith(f"Quota Monitoring ✓ {present[0]}"), text
        for line in present:
            assert line in text, text
        for word in absent:
            assert word not in text, text
        assert "Enforcement: block (monthly), alert (daily)" in text, text
        assert "Re-check: 30 min" in text, text

    def test_a_token_profile_with_a_stale_dollar_budget_prints_tokens(self, capsys, monkeypatch):
        """A token-type profile can still carry a dollar budget from an earlier cost setting (only by hand: the wizard
        saves 0). gip deploy quota puts no dollar budget on the default policy for it, so gip deploy and the gip init
        review name the token limits and no dollar amount."""
        stale = {**TOKEN_SETTINGS, "monthly_usd": 50.0, "daily_usd": 5.0}
        deploy_text = _flat(
            _deploy_outputs_text(_deployed_profile(stale, enable_finegrained_quotas=True)).split("Policies Table:")[1]
        )
        review_text = _init_review_text(stale, capsys, monkeypatch)
        for text in (deploy_text, review_text):
            assert "Monthly limit: 225,000,000 tokens" in text, text
            assert "Daily limit: 8,250,000 tokens" in text, text
            assert "$" not in text and "budget" not in text, text


# --- the runbook's emergency commands keep each kind of default's limits ----------------------------------


def _emergency_commands() -> list[str]:
    """The gip commands in RUNBOOKS.md "Disable enforcement in an emergency", in the order the page gives them."""
    import re

    doc = (REPO / "assets" / "docs" / "RUNBOOKS.md").read_text(encoding="utf-8")
    start = doc.index("### Disable enforcement in an emergency")
    section = doc[start : doc.index("\n### ", start + 1)]
    blocks = re.findall(r"```bash\n(.*?)```", section, flags=re.S)
    return [" ".join(block.replace("\\\n", " ").split()).removeprefix("poetry run gip ") for block in blocks]


class TestEmergencyRunbook:
    def test_dollar_form_first(self):
        commands = _emergency_commands()
        assert [c.split()[:2] for c in commands] == [["quota", "set-default"], ["quota", "set-default"]], commands
        assert "--monthly-usd" in commands[0] and "--monthly-tokens" not in commands[0]
        assert "--monthly-tokens" in commands[1] or "--monthly-limit" in commands[1]

    @pytest.mark.parametrize(
        "index,default,kept",
        [
            (0, _cost_default(), {"quota_mode": "cost", "monthly_cost_limit": 50.0, "monthly_token_limit": 0}),
            (1, _token_default(), {"quota_mode": "token", "monthly_token_limit": 300_000_000}),
        ],
        ids=["dollar-default", "token-default"],
    )
    def test_each_form_only_switches_enforcement(self, index, default, kept, capsys, monkeypatch):
        """Run on the kind of default it is for, the command keeps the limit and sets both modes to alert."""
        manager = _manager(default=default, exists=True)
        status, out, _ = _run(_emergency_commands()[index], manager, capsys, monkeypatch)
        assert status == 0, out
        stored = _kwargs(manager)
        assert {k: stored[k] for k in kept} == kept
        assert (stored["enforcement_mode"], stored["daily_enforcement_mode"]) == ("alert", "alert")

    @pytest.mark.parametrize("extra,daily", [("", 0.0), (" --daily-usd 5", 5.0)], ids=["left-out", "repeated"])
    def test_daily_budget_must_be_repeated(self, extra, daily, capsys, monkeypatch):
        """As the page says: the dollar form removes a daily budget unless --daily-usd repeats it."""
        manager = _manager(default=_cost_default(daily=5.0), exists=True)
        status, out, _ = _run(_emergency_commands()[0] + extra, manager, capsys, monkeypatch)
        assert status == 0, out
        assert _kwargs(manager)["daily_cost_limit"] == daily

    def test_says_which_deployment_uses_which(self):
        doc = (REPO / "assets" / "docs" / "RUNBOOKS.md").read_text(encoding="utf-8")
        start = doc.index("### Disable enforcement in an emergency")
        section = _flat(doc[start : doc.index("\n### ", start + 1)])
        assert "quota_limit_type: cost" in section and "quota_limit_type: token" in section
        assert "gip quota list --type default" in section
        assert "--daily-usd" in section


class TestUsageShowsTheClientFigure:
    """gip quota usage reads the client-telemetry fields of the user's month row, while the quota check with
    server-side metering in max mode decides on max(client, server_*) (LIVE_VALIDATION.md, LV-20: 2,937% shown for a
    block at 11,077%). The documents say which figure the command shows and where the enforced one is printed."""

    def test_usage_reads_the_client_fields_and_not_the_server_ones(self):
        from governed_inference_platform.cli.commands.quota import QuotaUsageCommand

        item = {
            "total_tokens": Decimal("29371"),
            "daily_tokens": Decimal("0"),
            "estimated_cost": Decimal("0.11"),
            "daily_cost_usd": Decimal("0"),
            "server_total_tokens": Decimal("110771"),
            "server_estimated_cost": Decimal("0.5"),
        }
        table = MagicMock()
        table.get_item.return_value = {"Item": item}
        dynamodb = MagicMock()
        dynamodb.Table.return_value = table
        with patch("boto3.resource", return_value=dynamodb):
            usage = QuotaUsageCommand()._get_user_usage(_deployed_profile(COST_SETTINGS), "user@example.com")
        assert usage["total_tokens"] == 29371
        assert usage["estimated_cost"] == Decimal("0.11")
        assert not any(key.startswith("server_") for key in usage), usage

    def test_cli_reference_says_which_figure_and_where_the_enforced_one_is(self):
        doc = (REPO / "assets" / "docs" / "CLI_REFERENCE.md").read_text(encoding="utf-8")
        start = doc.index("### `quota usage` - Show Usage")
        section = " ".join(doc[start : doc.index("\n### ", start + 1)].split())
        assert "the figures that client telemetry reports" in section
        assert "the higher of those and the server figures" in section
        assert "`gip validate --quota`" in section and "block message" in section
        assert "LV-20" in section

    def test_quota_monitoring_says_it_where_usage_and_metering_are_described(self):
        doc = " ".join((REPO / "assets" / "docs" / "QUOTA_MONITORING.md").read_text(encoding="utf-8").split())
        cli = doc[doc.index("### Managing Policies with CLI") : doc.index("### Token Value Shortcuts")]
        assert "`gip quota usage` shows the usage that client telemetry reports" in cli
        modes = doc[doc.index("### Shadow vs Max Mode") : doc.index("### Drift Alerts")]
        assert "`gip quota usage` and the quota monitor's alerts show the client figure" in modes
        limits = doc[doc.index("## Current Limitations") : doc.index("## CoWork 3P Usage Counting")]
        assert "**`gip quota usage` and the quota alerts show the client figure.**" in limits
