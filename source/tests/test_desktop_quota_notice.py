# ABOUTME: Pins the Claude Desktop quota notice: one text, true with quota on or off, printed by gip cowork generate
# ABOUTME: and by gip init when Desktop support is on (not for sign-in type none), and claiming no live test

"""Claude Desktop usage and per-user budgets.

`gip init` configures Claude Desktop only through the static MDM configuration that runs credential-process
(cowork_3p.build_mdm_config, credential_mode "helper" or "profile"); the Claude apps gateway is a separate
deployment that gip init does not configure. So in gip init, "Desktop enabled" always means the
credential-process path, and `gip cowork generate` writes configuration for that path only.

The notice prints whether quota is on or off, so every clause of it must hold in both cases. Sign-in type
`none` has no per-user identity and so no per-user budgets, and gets no notice.
"""

import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import questionary
from cleo.testers.application_tester import ApplicationTester

from governed_inference_platform.cli import create_application
from governed_inference_platform.cli.commands.init import InitCommand

REPO = Path(__file__).resolve().parents[2]

# What the notice must say (assets/docs/BLOG_COMPANION.md, "Claude Desktop usage and per-user budgets").
NOTICE_PHRASES = (
    "Claude Desktop usage is not counted toward per-user budgets on the credential-process path",
    # The check runs only when quotas are on: the notice says so rather than asserting a check.
    "When quotas are enabled, the quota is checked when Desktop's credentials are refreshed",
    # The conditions COWORK_3P.md and BLOG_COMPANION.md give for metering to count per user.
    "server-side metering in max mode (with Direct STS federation and SessionNameBinding=email)",
    "the Claude apps gateway",
    "not live-tested with Claude Desktop",
)


def _flat(text: str) -> str:
    return " ".join(text.split())


def _execute(command_line: str) -> ApplicationTester:
    tester = ApplicationTester(create_application())
    tester.execute(command_line)
    return tester


class _Stop(Exception):
    pass


def _run_desktop_step(enable_desktop: bool, auth_type: str = "oidc", quota: bool = True) -> str:
    """Drive gip init from the monitoring checkpoint to the settings-target question; return what it printed."""
    progress = MagicMock()
    progress.get_last_step.return_value = "monitoring_complete"
    progress.get_saved_data.return_value = {
        "auth_type": auth_type,
        "sso_enabled": auth_type == "oidc",
        "aws": {"region": "us-east-1"},
        "monitoring": {"enabled": True, "mode": "sidecar"},
        "quota": {"enabled": quota},
    }

    def confirm(message, *a, **k):
        prompt = MagicMock()
        prompt.ask.return_value = enable_desktop if str(message) == "Enable Claude Desktop support?" else False
        return prompt

    def select(message, *a, **k):
        if str(message) == "Settings deployment target:":
            raise _Stop()
        prompt = MagicMock()
        prompt.ask.return_value = k.get("default")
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


class TestInit:
    @pytest.mark.parametrize("quota", [True, False], ids=["quota-on", "quota-off"])
    @pytest.mark.parametrize("auth_type", ["oidc", "idc"])
    def test_notice_when_desktop_is_enabled(self, auth_type, quota):
        out = _run_desktop_step(True, auth_type, quota)
        for phrase in NOTICE_PHRASES:
            assert phrase in out, phrase

    def test_no_notice_when_desktop_is_off(self):
        out = _run_desktop_step(False)
        assert "per-user budgets" not in out

    def test_no_notice_for_sign_in_type_none(self):
        out = _run_desktop_step(True, "none", quota=False)
        assert "Claude Desktop MDM config will be generated during packaging" in out
        assert "per-user budgets" not in out


def _cowork_generate(tmp_path, capsys, monkeypatch, auth_type="oidc", quota=True) -> tuple[int, str]:
    """Run gip cowork generate on a profile with the given sign-in type and quota setting; return (status, output)."""
    monkeypatch.setenv("COLUMNS", "200")
    profile = MagicMock()
    profile.effective_auth_type = auth_type
    profile.quota_monitoring_enabled = quota
    profile.cowork_3p_extra_keys = {}
    profile.cowork_credential_mode = "helper"
    profile.cowork_credential_helper_ttl_sec = 3500
    config = MagicMock()
    config.active_profile = "p"
    config.get_profile.return_value = profile
    cowork = "governed_inference_platform.cli.commands.cowork"
    with (
        patch(f"{cowork}.Config") as config_cls,
        patch(f"{cowork}.get_source_region_for_profile", return_value="us-east-1"),
        patch(f"{cowork}.add_monitoring_config"),
        patch(f"{cowork}.add_websearch_mcp_config"),
    ):
        config_cls.load.return_value = config
        tester = _execute(f"cowork generate --format json -o {tmp_path}")
    return tester.status_code, _flat(capsys.readouterr().out)


class TestCoworkGenerate:
    @pytest.mark.parametrize("quota", [True, False], ids=["quota-on", "quota-off"])
    @pytest.mark.parametrize("auth_type", ["oidc", "idc"])
    def test_notice_whatever_the_quota(self, auth_type, quota, tmp_path, capsys, monkeypatch):
        status, out = _cowork_generate(tmp_path, capsys, monkeypatch, auth_type, quota)
        assert status == 0, out
        for phrase in NOTICE_PHRASES:
            assert phrase in out, phrase

    def test_no_notice_for_sign_in_type_none(self, tmp_path, capsys, monkeypatch):
        status, out = _cowork_generate(tmp_path, capsys, monkeypatch, "none", quota=False)
        assert status == 0, out
        assert "Generated 1 file(s)" in out
        assert "per-user budgets" not in out

    def test_notice_is_printed_not_written(self, tmp_path, capsys, monkeypatch):
        status, out = _cowork_generate(tmp_path, capsys, monkeypatch)
        assert status == 0, out
        assert "per-user budgets" in out
        assert "per-user budgets" not in json.dumps(json.loads((tmp_path / "cowork-3p-config.json").read_text()))


class TestOneText:
    def test_init_imports_the_cowork_constant(self):
        init_source = (REPO / "source/governed_inference_platform/cli/commands/init.py").read_text(encoding="utf-8")
        assert "from governed_inference_platform.cli.commands.cowork import DESKTOP_QUOTA_NOTICE" in init_source

    def test_the_text_appears_once_in_the_code(self):
        from governed_inference_platform.cli.commands.cowork import DESKTOP_QUOTA_NOTICE

        first_words = DESKTOP_QUOTA_NOTICE[:60]
        hits = [
            p
            for p in (REPO / "source" / "governed_inference_platform").rglob("*.py")
            if first_words in p.read_text(encoding="utf-8")
        ]
        assert len(hits) == 1, hits

    def test_claims_no_live_test(self):
        """LIVE_VALIDATION.md has no Claude Desktop entry, so the notice says not live-tested and nothing else."""
        from governed_inference_platform.cli.commands.cowork import DESKTOP_QUOTA_NOTICE

        text = DESKTOP_QUOTA_NOTICE.lower()
        assert "not live-tested" in text
        assert "verified" not in text
        assert text.count("tested") == text.count("not live-tested")


class TestCoworkDoc:
    def test_note_near_the_top_of_cowork_3p(self):
        doc = (REPO / "assets" / "docs" / "COWORK_3P.md").read_text(encoding="utf-8")
        top = _flat(doc[: doc.index("## Prerequisites")])
        assert "Claude Desktop usage is not counted toward per-user budgets" in top
        assert "server-side metering in `max` mode" in top
        assert "Claude apps gateway" in top
        assert "not live-tested with Claude Desktop" in top
        assert "(#how-cowork-usage-is-counted)" in top

    def test_quoted_output_equals_what_gip_init_prints(self):
        """The gip init transcript in COWORK_3P.md carries the note exactly as the tool prints it."""
        from governed_inference_platform.cli.commands.cowork import DESKTOP_QUOTA_NOTICE

        doc = (REPO / "assets" / "docs" / "COWORK_3P.md").read_text(encoding="utf-8")
        section = doc[doc.index("### Configuring via `gip init`") : doc.index("### Configuring via profile JSON")]
        quoted = [line for line in section.splitlines() if line.startswith("Note: Claude Desktop")]
        assert quoted == [f"Note: {DESKTOP_QUOTA_NOTICE}"]


# Each document that describes the note: the sentences that must carry the quota condition, the max-mode
# conditions and the sign-in type none exception.
DOCS_DESCRIBING_THE_NOTE = {
    "assets/docs/COWORK_3P.md": "> **Per-user budgets.**",
    "assets/docs/CLI_REFERENCE.md": "**Per-user budgets:** `gip cowork generate` prints a note",
    "QUICK_START.md": "> **Per-user budgets.** After **Yes**",
    "assets/docs/QUOTA_MONITORING.md": "## CoWork 3P Usage Counting",
    "assets/docs/BLOG_COMPANION.md": "## Claude Desktop usage and per-user budgets",
}


@pytest.mark.parametrize("path,anchor", list(DOCS_DESCRIBING_THE_NOTE.items()))
def test_docs_describe_the_note_as_printed(path, anchor):
    doc = (REPO / path).read_text(encoding="utf-8")
    start = doc.index(anchor)
    # The paragraph (or, for a heading, the section up to the next heading).
    end = doc.find("\n## ", start + 1) if anchor.startswith("## ") else doc.find("\n\n", start)
    text = _flat(doc[start:end])
    assert "when quotas are enabled" in text.lower(), text
    assert "SessionNameBinding=email" in text and "Direct STS federation" in text, text
    assert "sign-in type `none`" in text, text
