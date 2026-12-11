# ABOUTME: Pins gip package's result when a sidecar profile's collector cannot be built: exit 1 and no success line,
# ABOUTME: unless --allow-missing-collector keeps the warning and exit 0; central and IDC zero-binary are unaffected

"""`gip package` and the sidecar collector (otelcol).

In sidecar mode a user's client telemetry reaches CloudWatch, and the quota monitor, only through the collector
that the package ships. When the collector cannot be built, `gip package` still writes the rest of the package, but
it prints no success line, ends with a message that says what is missing and the ways forward, and exits 1.
`--allow-missing-collector` keeps the earlier result: a warning that names the option, the success line, exit 0.

The builds are stubbed; nothing here runs Go, downloads anything or calls AWS.
"""

import hashlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from cleo.testers.command_tester import CommandTester

from governed_inference_platform.cli.commands import package as package_mod
from governed_inference_platform.cli.commands.package import PackageCommand
from governed_inference_platform.config import Config, Profile

SUCCESS_LINE = "Package created successfully!"
BUILD_ERROR = "go mod download failed: module downloads are unreachable"
GO_VERSION = SimpleNamespace(returncode=0, stdout="go version go1.24.2 linux/amd64", stderr="")
ROLE_ARN = "arn:aws:iam::123456789012:role/gip-test-role"


def _profile(**overrides) -> Profile:
    fields = {
        "name": "test",
        "provider_domain": "company.okta.com",
        "client_id": "0oa0000000000000000",
        "credential_storage": "session",
        "aws_region": "us-east-1",
        "identity_pool_name": "test-pool",
        "allowed_bedrock_regions": ["us-east-1"],
        "monitoring_enabled": True,
        "monitoring_mode": "sidecar",
        "cowork_3p_enabled": False,
    }
    fields.update(overrides)
    return Profile(**fields)


def _idc_zero_binary_profile() -> Profile:
    """IAM Identity Center without a quota endpoint: no binaries, no local collector build."""
    return _profile(
        auth_type="idc",
        sso_enabled=False,
        provider_domain="none",
        client_id="none",
        idc_start_url="https://idc.example.com/start",
        idc_account_id="123456789012",
        idc_permission_set_name="BedrockDeveloperAccess",
    )


def _build_go_binaries(self, output_dir: Path, platforms: list, monitoring_enabled: bool) -> dict:
    """Stands in for the Go build: writes one credential-process and one otel-helper per platform."""
    executables, helpers = [], []
    for plat in platforms:
        exe = output_dir / f"credential-process-{plat}"
        exe.write_bytes(b"credential-process")
        executables.append((plat, exe))
        if monitoring_enabled:
            helper = output_dir / f"otel-helper-{plat}"
            helper.write_bytes(b"otel-helper")
            helpers.append((plat, helper))
    return {"executables": executables, "otel_helpers": helpers}


def _collector_built(output_dir: Path, platforms: list) -> None:
    (output_dir / "otelcol-linux-x64").write_bytes(b"otelcol")


def _package(
    monkeypatch, tmp_path, capsys, profile: Profile, build_otelcol, args: str = "", targets: str = "linux-x64", run=None
) -> SimpleNamespace:
    """Run `gip package --target-platform <targets> [args]` in tmp_path; return its exit code, output and stubs.

    `run` stands in for subprocess.run (default: every command succeeds and prints a Go 1.24 version).
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COLUMNS", "1000")  # rich folds long lines, paths included, at the console width
    config = MagicMock(spec=Config)
    config.get_profile.return_value = profile
    config.active_profile = profile.name
    otelcol = MagicMock(side_effect=build_otelcol)
    creators = {
        name: MagicMock()
        for name in (
            "_create_config",
            "_create_installer",
            "_create_documentation",
            "_create_claude_settings",
            "_create_claude_mcp_config",
            "_generate_collector_config",
        )
    }
    with (
        patch.object(Config, "load", return_value=config),
        patch.object(package_mod, "_is_interactive", return_value=False),
        patch.object(package_mod, "display_configuration_info"),
        patch("subprocess.run", run or MagicMock(return_value=GO_VERSION)),
        # IAM Identity Center zero-binary packaging asks STS for the user's e-mail address.
        patch("boto3.client", side_effect=RuntimeError("no AWS in unit tests")),
        patch.object(PackageCommand, "_resolve_federation", return_value=("direct", None, ROLE_ARN)),
        patch.object(PackageCommand, "_build_go_binaries", _build_go_binaries),
        patch.object(PackageCommand, "_build_otelcol", otelcol),
        patch.multiple(PackageCommand, **creators),
    ):
        exit_code = CommandTester(PackageCommand()).execute(f"--target-platform {targets} {args}".strip())
    out = capsys.readouterr().out
    packages = list((tmp_path / "dist" / profile.name).iterdir()) if (tmp_path / "dist" / profile.name).exists() else []
    return SimpleNamespace(
        exit_code=exit_code,
        out=" ".join(out.split()),  # rich wraps long lines; compare text, not line breaks or line endings
        otelcol=otelcol,
        creators=creators,
        package_dir=packages[0] if len(packages) == 1 else None,
    )


def _fail(output_dir: Path, platforms: list) -> None:
    raise RuntimeError(BUILD_ERROR)


REAL_BUILD_OTELCOL = PackageCommand._build_otelcol


def _real_build(output_dir: Path, platforms: list) -> None:
    """The real collector build; the go command, OCB and the host come from the test's stubs."""
    REAL_BUILD_OTELCOL(PackageCommand(), output_dir, platforms)


class TestCollectorBuildFails:
    def test_exit_code_is_1_without_the_success_line(self, monkeypatch, tmp_path, capsys):
        result = _package(monkeypatch, tmp_path, capsys, _profile(), _fail)

        assert result.exit_code == 1
        assert SUCCESS_LINE not in result.out
        result.otelcol.assert_called_once()

    def test_the_message_says_what_is_missing_and_the_ways_forward(self, monkeypatch, tmp_path, capsys):
        out = _package(monkeypatch, tmp_path, capsys, _profile(), _fail).out

        assert BUILD_ERROR in out
        message = out[out.index("The package was written without the sidecar collector") :]
        for phrase in (
            "Machines installed from it will send no client telemetry",
            "Go toolchain",
            "GOPROXY",
            "gip package --prepare-offline",
            "central monitoring",
            "--allow-missing-collector",
        ):
            assert phrase in message, phrase
        # The message is the last thing printed: no summary or distribution steps follow it.
        assert "Distribution steps" not in out
        assert "Package contents" not in out

    def test_the_rest_of_the_package_is_still_written(self, monkeypatch, tmp_path, capsys):
        result = _package(monkeypatch, tmp_path, capsys, _profile(), _fail)

        assert result.package_dir is not None
        assert (result.package_dir / "credential-process-linux-x64").is_file()
        assert (result.package_dir / "otel-helper-linux-x64").is_file()
        for name, creator in result.creators.items():
            assert creator.called, f"{name} was not called"
        assert f"Output directory: {result.package_dir}" in result.out


class TestCollectorBuildIncomplete:
    """The collector builds for some target platforms and not for others: the message names both."""

    def test_names_the_missing_and_the_built_collectors(self, linux_host, monkeypatch, tmp_path, capsys):
        result = _package(
            monkeypatch,
            tmp_path,
            capsys,
            _profile(),
            _real_build,
            targets="linux-x64,windows",
            run=_go(failing_goos="windows"),
        )

        assert result.exit_code == 1
        assert SUCCESS_LINE not in result.out
        message = result.out[result.out.index("The package was written without the sidecar collector") :]
        assert "without the sidecar collector (otelcol) for windows/amd64 (otelcol-windows.exe)" in message
        assert "Machines installed from it on those platforms will send no client telemetry" in message
        assert "The collector was built for linux/amd64 (otelcol-linux-x64)" in message
        assert "Machines installed from it will send no client telemetry" not in message
        assert "--allow-missing-collector" in message
        assert (result.package_dir / "otelcol-linux-x64").is_file()
        assert not (result.package_dir / "otelcol-windows.exe").exists()

        # With --allow-missing-collector the warning names the same targets instead of claiming all is lost.
        allowed_dir = tmp_path / "allowed"
        allowed_dir.mkdir()
        allowed = _package(
            monkeypatch,
            allowed_dir,
            capsys,
            _profile(),
            _real_build,
            "--allow-missing-collector",
            targets="linux-x64,windows",
            run=_go(failing_goos="windows"),
        )

        assert allowed.exit_code == 0
        warning = allowed.out[allowed.out.index("Warning: Could not build OTEL Collector sidecar") :]
        warning = warning[: warning.index(SUCCESS_LINE)]
        assert "Machines on windows/amd64 (otelcol-windows.exe) will send no client telemetry" in warning
        assert "the package has it for linux/amd64 (otelcol-linux-x64)" in warning
        assert "--allow-missing-collector" in warning
        assert "Sidecar telemetry will not work until the collector is built" not in allowed.out
        assert (allowed.package_dir / "otelcol-linux-x64").is_file()


class TestAllowMissingCollector:
    def test_keeps_the_earlier_result_and_names_the_option(self, monkeypatch, tmp_path, capsys):
        result = _package(monkeypatch, tmp_path, capsys, _profile(), _fail, "--allow-missing-collector")

        assert result.exit_code == 0
        assert SUCCESS_LINE in result.out
        warning = result.out[result.out.index("Warning: Could not build OTEL Collector sidecar") :]
        assert BUILD_ERROR in warning
        assert "--allow-missing-collector" in warning[: warning.index(SUCCESS_LINE)]
        assert "The package was written without the sidecar collector" not in result.out


class TestUnchanged:
    def test_a_build_that_succeeds(self, monkeypatch, tmp_path, capsys):
        result = _package(monkeypatch, tmp_path, capsys, _profile(), _collector_built)

        assert result.exit_code == 0
        assert SUCCESS_LINE in result.out
        assert "Could not build OTEL Collector sidecar" not in result.out
        assert (result.package_dir / "otelcol-linux-x64").is_file()

    def test_central_mode_builds_no_collector(self, monkeypatch, tmp_path, capsys):
        profile = _profile(monitoring_mode="central", otel_collector_endpoint="https://telemetry.example.com")
        result = _package(monkeypatch, tmp_path, capsys, profile, _fail)

        assert result.exit_code == 0
        assert SUCCESS_LINE in result.out
        result.otelcol.assert_not_called()

    def test_idc_zero_binary_builds_no_collector(self, monkeypatch, tmp_path, capsys):
        result = _package(monkeypatch, tmp_path, capsys, _idc_zero_binary_profile(), _fail)

        assert result.exit_code == 0
        assert SUCCESS_LINE in result.out
        assert "IDC zero-binary package mode" in result.out
        result.otelcol.assert_not_called()


# _build_otelcol itself: every way the collector can fail to build raises, so the command sees each of them.

OCB_ASSET = f"ocb_{package_mod.OCB_VERSION}_linux_amd64"
OCB_CONTENT = b"collector builder"


@pytest.fixture
def linux_host(monkeypatch, tmp_path):
    """A Linux x86_64 packaging host whose home (and so ~/.cache/ocb) is tmp_path, with a verified cached OCB."""
    monkeypatch.setattr(package_mod.platform, "system", lambda: "Linux")
    monkeypatch.setattr(package_mod.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(package_mod.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(package_mod, "_OCB_SHA256", {OCB_ASSET: hashlib.sha256(OCB_CONTENT).hexdigest()})
    ocb_dir = tmp_path / ".cache" / "ocb"
    ocb_dir.mkdir(parents=True)
    (ocb_dir / OCB_ASSET).write_bytes(OCB_CONTENT)
    # Stands in for OCB generating the collector source.
    monkeypatch.setattr(package_mod, "run_checked", MagicMock(return_value=SimpleNamespace(returncode=0, stderr="")))
    out = tmp_path / "out"
    out.mkdir()
    return out


def _go(version: str = "go1.24.2", failing_goos: str | None = None):
    """Stands in for the go command: `go version`, `go mod download`, and `go build -o <file>`."""

    def run(cmd, **kwargs):
        if cmd[:2] == ["go", "version"]:
            return SimpleNamespace(returncode=0, stdout=f"go version {version} linux/amd64", stderr="")
        if cmd[:2] == ["go", "build"]:
            if kwargs["env"]["GOOS"] == failing_goos:
                return SimpleNamespace(returncode=1, stdout="", stderr="compile error")
            Path(cmd[cmd.index("-o") + 1]).write_bytes(b"otelcol")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    return MagicMock(side_effect=run)


class TestBuildOtelcolRaises:
    def test_go_older_than_the_collector_needs(self, linux_host, monkeypatch):
        monkeypatch.setattr(package_mod.subprocess, "run", _go(version="go1.22.5"))
        with pytest.raises(RuntimeError, match="Go 1.23"):
            PackageCommand()._build_otelcol(linux_host, ["linux-x64"])

    def test_go_is_not_installed(self, linux_host, monkeypatch):
        missing = FileNotFoundError(2, "No such file or directory", "go")
        monkeypatch.setattr(package_mod.subprocess, "run", MagicMock(side_effect=missing))
        with pytest.raises(RuntimeError, match="Go not found"):
            PackageCommand()._build_otelcol(linux_host, ["linux-x64"])

    def test_go_version_fails(self, linux_host, monkeypatch):
        failing = SimpleNamespace(returncode=1, stdout="", stderr="go: broken toolchain")
        monkeypatch.setattr(package_mod.subprocess, "run", MagicMock(return_value=failing))
        with pytest.raises(RuntimeError, match="go version") as raised:
            PackageCommand()._build_otelcol(linux_host, ["linux-x64"])
        assert "broken toolchain" in str(raised.value)
        assert "not found" not in str(raised.value)

    def test_go_version_fails_and_prints_nothing(self, linux_host, monkeypatch):
        silent = SimpleNamespace(returncode=1, stdout="", stderr="")
        monkeypatch.setattr(package_mod.subprocess, "run", MagicMock(return_value=silent))
        with pytest.raises(RuntimeError, match="go version failed; ") as raised:
            PackageCommand()._build_otelcol(linux_host, ["linux-x64"])
        assert "()" not in str(raised.value)

    def test_one_platform_fails_after_the_others_are_built(self, linux_host, monkeypatch):
        monkeypatch.setattr(package_mod.subprocess, "run", _go(failing_goos="windows"))
        with pytest.raises(RuntimeError, match="otelcol-windows.exe"):
            PackageCommand()._build_otelcol(linux_host, ["linux-x64", "windows"])
        assert (linux_host / "otelcol-linux-x64").is_file()
        assert not (linux_host / "otelcol-windows.exe").exists()

    def test_every_platform_built(self, linux_host, monkeypatch):
        monkeypatch.setattr(package_mod.subprocess, "run", _go())
        PackageCommand()._build_otelcol(linux_host, ["linux-x64", "windows"])
        assert (linux_host / "otelcol-linux-x64").is_file()
        assert (linux_host / "otelcol-windows.exe").is_file()
