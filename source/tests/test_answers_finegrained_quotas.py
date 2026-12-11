# ABOUTME: Pins the answers-file key quota.enable_finegrained_quotas: it sets the profile field, the export writes it,
# ABOUTME: it is validated like its neighbours, and an answers file without it gives exactly the profile it gave before

"""`quota.enable_finegrained_quotas` in `gip init --from-file` answers files.

The key is named like the profile field it sets (`enable_finegrained_quotas`) and like its neighbour
`quota.enable_bypass_detection`. An answers file without the key leaves the field as it was: false for a new
profile (the field's default), and unchanged when `--force` overwrites a profile in which an administrator set the
field by hand. The interactive wizard has no question for it.

`fixtures/answers_profile_before_finegrained_key.json` is the profile that `gip init --from-file` saved for
`ANSWERS` before the key existed, with the two timestamps removed. A deliberate change to what an answers file gives
updates that file in the same change.
"""

import json
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from governed_inference_platform.cli.commands.init import InitCommand
from governed_inference_platform.config import Config, Profile
from tests.support.cli import CliTester

BEFORE = Path(__file__).resolve().parent / "fixtures" / "answers_profile_before_finegrained_key.json"

# Each value the profile would otherwise take from the model catalogue is set, so the expected profile does not
# move with catalogue changes.
ANSWERS = """
okta:
  domain: company.okta.com
  client_id: 0oa0000000000000000
aws:
  region: us-east-1
  identity_pool_name: gip-auth
  selected_model: us.anthropic.claude-sonnet-4-5-20250929-v1:0
  cross_region_profile: us
  selected_source_region: us-east-1
  allowed_bedrock_regions: [us-east-1, us-east-2, us-west-2]
monitoring:
  enabled: true
  mode: sidecar
quota:
  enabled: true
  limit_type: cost
  monthly_cost_limit: 50.0
  monthly_enforcement_mode: block
  enable_bypass_detection: true
metering:
  enabled: true
  mode: shadow
"""

# Set from the clock on every save, so no two saves agree on them.
TIMESTAMPS = ("created_at", "updated_at")


@pytest.fixture
def config_paths(tmp_path):
    """Keep profiles in tmp_path and never reach AWS."""
    config_dir = tmp_path / ".gip"
    profiles_dir = config_dir / "profiles"
    profiles_dir.mkdir(parents=True)
    config_file = config_dir / "config.json"
    config_file.write_text(json.dumps({"schema_version": "2.0", "active_profile": None}), encoding="utf-8")
    with (
        patch.object(Config, "CONFIG_DIR", config_dir),
        patch.object(Config, "CONFIG_FILE", config_file),
        patch.object(Config, "PROFILES_DIR", profiles_dir),
        patch.object(InitCommand, "_stack_exists", side_effect=Exception("no AWS in unit tests")),
    ):
        yield profiles_dir


@pytest.fixture
def tester():
    return CliTester(InitCommand())


def _answers(tmp_path: Path, metering: bool = True, **quota) -> Path:
    """ANSWERS with the given quota keys added, written to a file."""
    answers = yaml.safe_load(ANSWERS)
    answers["quota"].update(quota)
    answers["metering"]["enabled"] = metering
    path = tmp_path / "answers.yaml"
    path.write_text(yaml.safe_dump(answers, sort_keys=False), encoding="utf-8")
    return path


def _saved(profiles_dir: Path, name: str) -> dict:
    return json.loads((profiles_dir / f"{name}.json").read_text(encoding="utf-8"))


def _hand_edit(profiles_dir: Path, name: str, **fields) -> None:
    """Change fields in the saved profile file, as an administrator would by hand."""
    path = profiles_dir / f"{name}.json"
    profile = json.loads(path.read_text(encoding="utf-8"))
    profile.update(fields)
    path.write_text(json.dumps(profile, indent=2), encoding="utf-8")


def _differences(saved: dict, expected: dict) -> dict:
    """Every field whose value differs, as {field: (saved, expected)}; the timestamps are not compared.

    A field the expected profile does not have (one added to Profile after it was written) must hold its default.
    """
    defaults = Profile(
        name="defaults",
        provider_domain="example.com",
        client_id="defaults",
        credential_storage="session",
        aws_region="us-east-1",
        identity_pool_name="defaults",
    ).to_dict()
    differences = {}
    for field in (expected.keys() | saved.keys()) - set(TIMESTAMPS):
        want = expected[field] if field in expected else defaults.get(field)
        if saved.get(field) != want:
            differences[field] = (saved.get(field, "<missing>"), want)
    return differences


def _errors(output: str) -> str:
    return " ".join(output.split())


class TestWithoutTheKey:
    def test_the_profile_is_the_one_it_was_before(self, config_paths, tester, tmp_path):
        before = json.loads(BEFORE.read_text(encoding="utf-8"))
        assert tester.run(f"--from-file {_answers(tmp_path)} --profile-name ci") == 0
        saved = _saved(config_paths, "ci")
        assert _differences(saved, before) == {}
        assert saved["enable_finegrained_quotas"] is False

    def test_force_keeps_a_hand_edited_value(self, config_paths, tester, tmp_path):
        before = json.loads(BEFORE.read_text(encoding="utf-8"))
        answers = _answers(tmp_path)
        assert tester.run(f"--from-file {answers} --profile-name ci") == 0
        _hand_edit(config_paths, "ci", enable_finegrained_quotas=True)

        assert tester.run(f"--from-file {answers} --profile-name ci --force") == 0

        assert _differences(_saved(config_paths, "ci"), {**before, "enable_finegrained_quotas": True}) == {}


class TestWithTheKey:
    def test_true_sets_the_profile_field(self, config_paths, tester, tmp_path):
        assert tester.run(f"--from-file {_answers(tmp_path, enable_finegrained_quotas=True)} --profile-name ci") == 0
        assert _saved(config_paths, "ci")["enable_finegrained_quotas"] is True

    def test_only_that_field_changes(self, config_paths, tester, tmp_path):
        before = json.loads(BEFORE.read_text(encoding="utf-8"))
        assert tester.run(f"--from-file {_answers(tmp_path, enable_finegrained_quotas=True)} --profile-name ci") == 0
        assert _differences(_saved(config_paths, "ci"), {**before, "enable_finegrained_quotas": True}) == {}

    def test_false_overwrites_a_hand_edited_true(self, config_paths, tester, tmp_path):
        assert tester.run(f"--from-file {_answers(tmp_path)} --profile-name ci") == 0
        _hand_edit(config_paths, "ci", enable_finegrained_quotas=True)

        answers = _answers(tmp_path, enable_finegrained_quotas=False)
        assert tester.run(f"--from-file {answers} --profile-name ci --force") == 0

        assert _saved(config_paths, "ci")["enable_finegrained_quotas"] is False

    @pytest.mark.parametrize(("word", "expected"), [("yes", True), ("on", True), ("no", False), ("off", False)])
    def test_an_unquoted_yaml_boolean_word_is_a_boolean(self, config_paths, tester, tmp_path, word, expected):
        """YAML reads the unquoted words yes, no, on and off as booleans, for this key as for every boolean key."""
        neighbour = "  enable_bypass_detection: true\n"
        assert ANSWERS.count(neighbour) == 1
        path = tmp_path / "answers.yaml"
        path.write_text(
            ANSWERS.replace(neighbour, f"{neighbour}  enable_finegrained_quotas: {word}\n"), encoding="utf-8"
        )

        assert tester.run(f"--from-file {path} --profile-name ci") == 0

        assert _saved(config_paths, "ci")["enable_finegrained_quotas"] is expected

    @pytest.mark.parametrize(
        "value",
        [pytest.param("true", id="quoted-true"), pytest.param("yes", id="quoted-yes"), 1, 0, ["true"]],
    )
    def test_a_value_that_is_not_a_boolean_is_an_error(self, config_paths, tester, tmp_path, capsys, value):
        rc = tester.run(f"--from-file {_answers(tmp_path, enable_finegrained_quotas=value)} --profile-name ci")
        assert rc == 1
        assert f"quota.enable_finegrained_quotas: must be true or false (got '{value}')" in _errors(
            capsys.readouterr().out
        )
        assert not (config_paths / "ci.json").exists()

    def test_true_without_quota_is_an_error(self, config_paths, tester, tmp_path, capsys):
        answers = _answers(tmp_path, metering=False, enabled=False, enable_finegrained_quotas=True)

        assert tester.run(f"--from-file {answers} --profile-name ci") == 1

        out = _errors(capsys.readouterr().out)
        assert "quota.enable_finegrained_quotas: fine-grained quota policies require quota.enabled=true" in out
        assert "metering.enabled" not in out  # the only problem in the file is the new key
        assert not (config_paths / "ci.json").exists()

    def test_false_without_quota_is_accepted(self, config_paths, tester, tmp_path):
        answers = _answers(tmp_path, metering=False, enabled=False, enable_finegrained_quotas=False)

        assert tester.run(f"--from-file {answers} --profile-name ci") == 0
        assert _saved(config_paths, "ci")["enable_finegrained_quotas"] is False


class TestExport:
    @pytest.mark.parametrize("value", [True, False])
    def test_export_writes_the_key(self, config_paths, tester, tmp_path, value):
        assert tester.run(f"--from-file {_answers(tmp_path)} --profile-name ci") == 0
        _hand_edit(config_paths, "ci", enable_finegrained_quotas=value)
        exported = tmp_path / "exported.yaml"

        assert tester.run(f"--export-answers {exported} --profile-name ci") == 0

        assert yaml.safe_load(exported.read_text(encoding="utf-8"))["quota"]["enable_finegrained_quotas"] is value

    def test_export_then_import_keeps_the_value(self, config_paths, tester, tmp_path):
        assert tester.run(f"--from-file {_answers(tmp_path)} --profile-name ci") == 0
        _hand_edit(config_paths, "ci", enable_finegrained_quotas=True)
        exported = tmp_path / "exported.yaml"
        assert tester.run(f"--export-answers {exported} --profile-name ci") == 0

        assert tester.run(f"--from-file {exported} --profile-name copy") == 0

        assert _saved(config_paths, "copy")["enable_finegrained_quotas"] is True
