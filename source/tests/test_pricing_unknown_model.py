# ABOUTME: Tests for pricing a model ID that the price table in shared/pricing.py does not know
# ABOUTME: Pins the warning, the UNKNOWN_MODEL_POLICY values, the alarm wiring and today's numbers for known IDs

"""A model ID that matches no rate family is priced with a warning, never silently.

``resolve_model_family`` reaches its last step for an ID that names no family (no "fable",
"opus", "haiku" or "sonnet"), is not an OpenAI ID and is not an application inference
profile ARN, for example an Amazon Nova, Meta Llama or Qwen ID, or an empty model ID. Those
IDs are priced by ``UNKNOWN_MODEL_POLICY`` and log one structured warning per model ID per
function instance, which is also an embedded CloudWatch metric that the stacks alarm on.

The differential tests pin every ID that already had a rate: same family and same rates under
the default policy. ``fixtures/pricing_base_families.json`` is the golden file of that behaviour, written by
``fixtures/make_pricing_snapshot.py`` from the working tree's module. After a deliberate change to a rate, a
family match or the model catalogue, rebuild it and commit the result (the JSON diff shows which IDs changed)::

    cd source && poetry run python tests/fixtures/make_pricing_snapshot.py

``test_golden_file_is_current`` fails while the committed file differs from what the generator writes.
"""

from __future__ import annotations

import base64
import gzip
import importlib.util
import json
import math
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
LAMBDA_FUNCTIONS = ROOT / "deployment" / "infrastructure" / "lambda-functions"
INFRA = ROOT / "deployment" / "infrastructure"
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "pricing_base_families.json"
GENERATOR = Path(__file__).resolve().parent / "fixtures" / "make_pricing_snapshot.py"
REGENERATE = "cd source && poetry run python tests/fixtures/make_pricing_snapshot.py"
if str(LAMBDA_FUNCTIONS) not in sys.path:
    sys.path.insert(0, str(LAMBDA_FUNCTIONS))

from shared import pricing  # noqa: E402

from tests.test_cloudformation import CloudFormationLoader  # noqa: E402

EVENT = "unknown_model_default_family"
POLICY_EVENT = "unknown_model_policy_unrecognised"
RATE_KEYS = ("input", "output", "cache_read", "cache_write")
UNKNOWN_IDS = (
    "us.amazon.nova-pro-v1:0",
    "us.meta.llama4-maverick-17b-instruct-v1:0",
    "qwen.qwen3-coder-30b-a3b-v1:0",
    "mistral.mistral-large-2407-v1:0",
    "some-random-model",
)
KNOWN_IDS = (
    "us.anthropic.claude-sonnet-4-6-v1",
    "global.anthropic.claude-opus-4-7",
    "eu.anthropic.claude-haiku-4-5-20251001-v1:0",
    "us.anthropic.claude-fable-5",
    "us.anthropic.claude-opus-4-1-20250805-v1:0",
    "global.openai.gpt-6-sol",
    "global.openai.gpt-9-unreleased",
    "arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/team",
)
# The families each policy prices an unknown ID at.
POLICY_FAMILY = {
    "default_family": "sonnet",
    "zero_and_warn": "unknown-model-zero",
    "max_family_and_warn": "unknown-model-max",
}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.delenv("UNKNOWN_MODEL_POLICY", raising=False)
    monkeypatch.delenv("BEDROCK_PRICING_RATES_JSON", raising=False)
    monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME", raising=False)
    pricing.reset_pricing_warnings()
    yield
    pricing.reset_pricing_warnings()


def _lines(out: str) -> list[dict]:
    """The JSON log lines in ``out``; the handlers also print plain "INFO: ..." lines."""
    return [json.loads(line) for line in out.splitlines() if line.startswith("{")]


def _events(out: str, event: str) -> list[dict]:
    return [line for line in _lines(out) if line.get("event") == event]


def _no_family_substring(model_id: str) -> bool:
    """Independent statement of which IDs reach the last step of resolve_model_family."""
    lower = model_id.lower()
    return not any(
        part in lower for part in ("fable", "opus", "haiku", "sonnet", "openai.", ":application-inference-profile/")
    )


# --- One structured warning per model ID ------------------------------------------------------


def test_unknown_id_warns_once_with_model_id_and_family(capsys):
    assert pricing.resolve_model_family("us.amazon.nova-pro-v1:0") == "sonnet"
    warnings = _events(capsys.readouterr().out, EVENT)
    assert len(warnings) == 1
    warning = warnings[0]
    assert warning["level"] == "WARNING"
    assert warning["model_id"] == "us.amazon.nova-pro-v1:0"
    assert warning["metered_family"] == "sonnet"
    assert warning["policy"] == "default_family"

    assert pricing.resolve_model_family("us.amazon.nova-pro-v1:0") == "sonnet"
    assert capsys.readouterr().out == ""


def test_two_unknown_ids_warn_twice(capsys):
    pricing.resolve_model_family("us.amazon.nova-pro-v1:0")
    pricing.resolve_model_family("us.meta.llama4-maverick-17b-instruct-v1:0")
    pricing.resolve_model_family("us.amazon.nova-pro-v1:0")
    warnings = _events(capsys.readouterr().out, EVENT)
    assert [w["model_id"] for w in warnings] == [
        "us.amazon.nova-pro-v1:0",
        "us.meta.llama4-maverick-17b-instruct-v1:0",
    ]


def test_empty_model_id_is_priced_with_a_warning(capsys):
    """The metering processor turns a missing modelId into "", which reaches the same last step."""
    assert pricing.resolve_model_family("") == "sonnet"
    warnings = _events(capsys.readouterr().out, EVENT)
    assert len(warnings) == 1
    assert warnings[0]["model_id"] == ""


@pytest.mark.parametrize("model_id", KNOWN_IDS)
def test_known_ids_do_not_log_the_unknown_model_warning(model_id, capsys):
    pricing.resolve_model_family(model_id)
    assert _events(capsys.readouterr().out, EVENT) == []


def test_model_id_is_logged_as_a_bounded_json_value(capsys):
    """The ID comes from a request record or client telemetry: quoted by json.dumps, and cut to a bound."""
    hostile = 'x"}\n{"level": "INFO", "event": "forged"}' + "\u2028" + "a" * 5000
    pricing.resolve_model_family(hostile)
    out = capsys.readouterr().out
    assert len(out.splitlines()) == 1, "the ID must not be able to start a new log line"
    warning = json.loads(out)
    assert warning["event"] == EVENT
    assert len(warning["model_id"]) == pricing.LOGGED_VALUE_MAX_CHARS
    assert hostile.startswith(warning["model_id"])
    assert warning["model_id_length"] == len(hostile)
    assert warning["model_id_truncated"] is True
    assert "forged" not in warning["detail"]
    assert "\u2028" not in out, "non-ASCII is escaped, so no line or paragraph separator reaches the log"


def test_short_model_id_has_no_truncation_fields(capsys):
    pricing.resolve_model_family("deepseek.r1-v1:0")
    warning = _events(capsys.readouterr().out, EVENT)[0]
    assert "model_id_truncated" not in warning
    assert "model_id_length" not in warning


def _distinct_unknown_ids(count: int, start: int = 0) -> list[str]:
    return [f"us.example.model-{n:05d}-v1:0" for n in range(start, start + count)]


def test_warnings_stop_after_the_limit_of_distinct_unknown_ids(monkeypatch, capsys):
    """One line per ID for the first 1,000 distinct IDs, one limit line, then none."""
    monkeypatch.setenv("UNKNOWN_MODEL_POLICY", "zero_and_warn")
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "gip-quota-monitor")
    limit = pricing.UNKNOWN_MODEL_WARNING_LIMIT
    assert limit == 1000
    ids = _distinct_unknown_ids(limit + 50)
    for model_id in ids[:limit]:
        assert pricing.resolve_model_family(model_id) == "unknown-model-zero"
    lines = _lines(capsys.readouterr().out)
    assert [line["model_id"] for line in lines] == ids[:limit]  # the 1,000th still gets its own line
    assert all(line["event"] == EVENT for line in lines)

    assert pricing.resolve_model_family(ids[limit]) == "unknown-model-zero"  # the 1,001st
    limit_lines = _lines(capsys.readouterr().out)
    assert len(limit_lines) == 1
    limit_line = limit_lines[0]
    assert limit_line["event"] == "unknown_model_warning_limit_reached"
    assert limit_line["level"] == "WARNING"
    assert limit_line["limit"] == limit
    assert (limit_line["policy"], limit_line["metered_family"]) == ("zero_and_warn", "unknown-model-zero")
    assert "model_id" not in limit_line
    # The limit line carries the same embedded metric, so the alarm still gets a datapoint.
    assert limit_line["_aws"]["CloudWatchMetrics"][0]["Namespace"] == "GIP/Pricing"
    assert limit_line["UnknownModelPriced"] == 1
    assert limit_line["FunctionName"] == "gip-quota-monitor"

    for model_id in ids[limit + 1 :] + ids[:5]:
        assert pricing.resolve_model_family(model_id) == "unknown-model-zero"  # pricing unchanged past the limit
    assert capsys.readouterr().out == ""
    assert len(pricing._UNKNOWN_MODEL_IDS) == limit
    assert len(pricing._WARNED_KEYS) <= 1  # only the limit key
    assert pricing._WARNED_KEYS == {("unknown_model_warning_limit_reached",)}


def test_limit_does_not_change_pricing_or_known_ids(capsys):
    for model_id in _distinct_unknown_ids(pricing.UNKNOWN_MODEL_WARNING_LIMIT + 1):
        pricing.resolve_model_family(model_id)
    capsys.readouterr()
    assert pricing.resolve_model_family("us.amazon.nova-pro-v1:0") == "sonnet"
    assert pricing.resolve_model_family("global.openai.gpt-9-unreleased") == "openai-unpriced"
    assert _events(capsys.readouterr().out, "unpriced_openai_model") != [], "the existing warnings keep their own set"


def test_warn_once_set_is_keyed_on_the_bounded_id(capsys):
    """Two IDs that agree on their first 256 characters are one entry and one line."""
    prefix = "x" * pricing.LOGGED_VALUE_MAX_CHARS
    pricing.resolve_model_family(prefix + "a" * 1000)
    pricing.resolve_model_family(prefix + "b" * 1000)
    assert len(_events(capsys.readouterr().out, EVENT)) == 1
    assert pricing._UNKNOWN_MODEL_IDS == {prefix}


# --- The warning is an embedded metric that the stacks alarm on -------------------------------


def test_warning_line_is_an_embedded_cloudwatch_metric(monkeypatch, capsys):
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "gip-metering-processor")
    pricing.resolve_model_family("us.amazon.nova-pro-v1:0")
    warning = _events(capsys.readouterr().out, EVENT)[0]
    directive = warning["_aws"]["CloudWatchMetrics"]
    assert directive == [
        {
            "Namespace": "GIP/Pricing",
            "Dimensions": [["FunctionName"]],
            "Metrics": [{"Name": "UnknownModelPriced", "Unit": "Count"}],
        }
    ]
    assert isinstance(warning["_aws"]["Timestamp"], int)
    assert warning["UnknownModelPriced"] == 1
    assert warning["FunctionName"] == "gip-metering-processor"


def _template(name: str) -> dict:
    with open(INFRA / name, encoding="utf-8") as handle:
        return yaml.load(handle, Loader=CloudFormationLoader)  # nosec B506


def _pricing_function_dirs() -> set[str]:
    """Lambda directories whose code imports shared.pricing: the functions that price usage."""
    dirs = set()
    for path in LAMBDA_FUNCTIONS.glob("*/*.py"):
        if path.parent.name == "shared":
            continue
        text = path.read_text(encoding="utf-8")
        if "from shared.pricing import" in text or "from shared import pricing" in text:
            dirs.add(path.parent.name)
    return dirs


def _functions_with_code(dirs: set[str]) -> list[tuple[str, str, dict]]:
    """(template, logical ID, resource) of every AWS::Lambda::Function whose Code is one of ``dirs``."""
    found = []
    for path in sorted(INFRA.glob("*.yaml")):
        template = _template(path.name)
        for logical_id, resource in (template.get("Resources") or {}).items():
            if resource.get("Type") != "AWS::Lambda::Function":
                continue
            code = resource.get("Properties", {}).get("Code")
            if isinstance(code, str) and code.rstrip("/").rsplit("/", 1)[-1] in dirs:
                found.append((path.name, logical_id, resource))
    return found


def test_the_functions_that_price_usage_are_the_ones_this_change_covers():
    """A new caller of shared.pricing must be added to the templates below; this test names it."""
    assert _pricing_function_dirs() == {"metering_processor", "quota_monitor"}
    assert sorted((t, logical_id) for t, logical_id, _ in _functions_with_code(_pricing_function_dirs())) == [
        ("quota-metering.yaml", "MeteringProcessorFunction"),
        ("quota-monitoring.yaml", "QuotaMonitorFunction"),
    ]


@pytest.mark.parametrize(
    ("template_name", "function_id"),
    [("quota-metering.yaml", "MeteringProcessorFunction"), ("quota-monitoring.yaml", "QuotaMonitorFunction")],
)
def test_policy_parameter_reaches_the_function(template_name, function_id):
    template = _template(template_name)
    parameter = template["Parameters"]["UnknownModelPolicy"]
    assert parameter["Default"] == "default_family"
    assert parameter["AllowedValues"] == ["default_family", "zero_and_warn", "max_family_and_warn"]
    env = template["Resources"][function_id]["Properties"]["Environment"]["Variables"]
    assert env["UNKNOWN_MODEL_POLICY"] == {"Ref": "UnknownModelPolicy"}
    grouped = [
        p for g in template["Metadata"]["AWS::CloudFormation::Interface"]["ParameterGroups"] for p in g["Parameters"]
    ]
    assert "UnknownModelPolicy" in grouped
    assert "UnknownModelPolicy" in template["Metadata"]["AWS::CloudFormation::Interface"]["ParameterLabels"]


def _breaches(operator: str, threshold: float, value: float) -> bool:
    """Whether one datapoint of ``value`` breaches an alarm with this comparison operator and threshold."""
    return {
        "GreaterThanThreshold": value > threshold,
        "GreaterThanOrEqualToThreshold": value >= threshold,
        "LessThanThreshold": value < threshold,
        "LessThanOrEqualToThreshold": value <= threshold,
    }[operator]


@pytest.mark.parametrize(
    ("template_name", "function_id", "actions", "period"),
    [
        (
            "quota-metering.yaml",
            "MeteringProcessorFunction",
            {"Fn::If": ["HasAlarmTopic", [{"Ref": "AlarmTopicArn"}], {"Ref": "AWS::NoValue"}]},
            300,  # the stack's InvalidRecords alarm period
        ),
        (
            "quota-monitoring.yaml",
            "QuotaMonitorFunction",
            [{"Fn::If": ["CreateTopic", {"Ref": "QuotaAlertTopic"}, {"Ref": "AlertTopicArn"}]}],
            900,  # the quota monitor runs every 15 minutes
        ),
    ],
)
def test_each_pricing_function_has_an_unknown_model_alarm(template_name, function_id, actions, period):
    """Same pattern as the stack's other alarms on GIP/* embedded metrics, scoped to its own function."""
    resources = _template(template_name)["Resources"]
    alarms = [
        r["Properties"]
        for r in resources.values()
        if r["Type"] == "AWS::CloudWatch::Alarm"
        and r["Properties"].get("Namespace") == "GIP/Pricing"
        and r["Properties"].get("MetricName") == "UnknownModelPriced"
    ]
    assert len(alarms) == 1
    alarm = alarms[0]
    assert alarm["Dimensions"] == [{"Name": "FunctionName", "Value": {"Ref": function_id}}]
    assert alarm["Statistic"] == "Sum"
    assert alarm["Period"] == period
    assert alarm["EvaluationPeriods"] == 1
    assert alarm.get("DatapointsToAlarm", 1) == 1
    # One warning line is one datapoint of 1 in the period: it must breach, and no datapoint must not.
    operator, threshold = alarm["ComparisonOperator"], float(alarm["Threshold"])
    assert (operator, threshold) in {("GreaterThanThreshold", 0.0), ("GreaterThanOrEqualToThreshold", 1.0)}
    assert _breaches(operator, threshold, 1.0)
    assert not _breaches(operator, threshold, 0.0)
    assert alarm["TreatMissingData"] == "notBreaching"
    assert alarm["AlarmActions"] == actions


# --- UNKNOWN_MODEL_POLICY ---------------------------------------------------------------------


@pytest.mark.parametrize("policy", ["", "default_family"])
def test_default_policy_keeps_sonnet_rates(policy, monkeypatch, capsys):
    if policy:
        monkeypatch.setenv("UNKNOWN_MODEL_POLICY", policy)
    family = pricing.resolve_model_family("us.amazon.nova-pro-v1:0")
    assert family == "sonnet"
    assert pricing.get_rates()[family] == {"input": 3.00, "output": 15.00, "cache_read": 0.30, "cache_write": 3.75}
    assert _events(capsys.readouterr().out, EVENT)[0]["policy"] == "default_family"


def test_zero_and_warn_prices_at_zero(monkeypatch, capsys):
    monkeypatch.setenv("UNKNOWN_MODEL_POLICY", "zero_and_warn")
    family = pricing.resolve_model_family("us.amazon.nova-pro-v1:0")
    assert family == "unknown-model-zero"
    assert pricing.get_rates()[family] == dict.fromkeys(RATE_KEYS, 0.0)
    assert pricing.calculate_cost(1_000_000, 1_000_000, 1_000_000, 1_000_000, family) == 0.0
    warning = _events(capsys.readouterr().out, EVENT)[0]
    assert (warning["policy"], warning["metered_family"]) == ("zero_and_warn", "unknown-model-zero")


def _short_context_families(rates: dict) -> dict:
    return {
        family: r
        for family, r in rates.items()
        if not family.endswith("-long") and family not in ("unknown-model-max", "unknown-model-zero")
    }


def test_max_family_and_warn_prices_each_token_type_at_the_highest_rate(monkeypatch, capsys):
    monkeypatch.setenv("UNKNOWN_MODEL_POLICY", "max_family_and_warn")
    family = pricing.resolve_model_family("us.amazon.nova-pro-v1:0")
    assert family == "unknown-model-max"
    rates = pricing.get_rates()
    expected = {k: max(r.get(k, 0) for r in _short_context_families(rates).values()) for k in RATE_KEYS}
    assert rates[family] == expected
    # With today's table those are the Claude Opus 4 / 4.1 rates on every token type.
    assert (
        rates[family]
        == rates["opus-legacy"]
        == {
            "input": 15.00,
            "output": 75.00,
            "cache_read": 1.50,
            "cache_write": 18.75,
        }
    )
    warning = _events(capsys.readouterr().out, EVENT)[0]
    assert (warning["policy"], warning["metered_family"]) == ("max_family_and_warn", "unknown-model-max")


@pytest.mark.parametrize(
    "tokens", [(1_000_000, 0, 0, 0), (0, 1_000_000, 0, 0), (0, 0, 1_000_000, 0), (0, 0, 0, 1_000_000), (7, 3, 11, 5)]
)
def test_max_family_never_costs_less_than_a_known_short_context_family(tokens):
    rates = pricing.get_rates()
    ceiling = pricing.calculate_cost(*tokens, model_family="unknown-model-max", rates=rates)
    for family in _short_context_families(rates):
        assert ceiling >= pricing.calculate_cost(*tokens, model_family=family, rates=rates) - 1e-12, family


def test_max_family_follows_rate_overrides(monkeypatch):
    monkeypatch.setenv("BEDROCK_PRICING_RATES_JSON", '{"sonnet": {"input": 40.0}, "custom": {"output": "x"}}')
    rates = pricing.get_rates()
    assert rates["unknown-model-max"]["input"] == 40.0
    assert rates["unknown-model-max"]["output"] == 75.0  # the non-numeric override is not a rate
    assert rates["unknown-model-zero"] == dict.fromkeys(RATE_KEYS, 0.0)


def test_max_family_under_an_override_that_lowers_the_top_family_and_adds_infinity(monkeypatch):
    """Recomputed from the merged table only: not from the max family of the defaults, and never infinite."""
    monkeypatch.setenv(
        "BEDROCK_PRICING_RATES_JSON",
        '{"opus-legacy": {"input": 1.0, "output": 1.0, "cache_read": 0.1, "cache_write": 1.0},'
        ' "custom": {"input": Infinity, "output": -Infinity, "cache_read": NaN, "cache_write": 2.0}}',
    )
    rates = pricing.get_rates()
    # With Claude Opus 4 / 4.1 lowered, the highest rates left are the OpenAI ones (openai-gpt-6-astra-us).
    assert rates["unknown-model-max"] == {"input": 11.0, "output": 55.0, "cache_read": 1.1, "cache_write": 13.75}
    assert rates["unknown-model-max"] == {k: rates["openai-gpt-6-astra-us"][k] for k in RATE_KEYS}
    cost = pricing.calculate_cost(1_000_000, 1_000_000, 1_000_000, 1_000_000, "unknown-model-max", rates=rates)
    assert math.isfinite(cost)


def test_max_family_leaves_out_the_two_unknown_model_families(monkeypatch):
    """The max family of the defaults (15/75/1.5/18.75) must not feed the maximum after an override."""
    monkeypatch.setenv(
        "BEDROCK_PRICING_RATES_JSON",
        '{"opus-legacy": {"input": 1.0, "output": 1.0, "cache_read": 0.1, "cache_write": 1.0}}',
    )
    rates = pricing.get_rates()
    known = _short_context_families(rates)
    assert rates["unknown-model-max"] == {k: max(r.get(k, 0) for r in known.values()) for k in RATE_KEYS}
    assert rates["unknown-model-max"]["output"] < 75.0


@pytest.mark.parametrize("value", [" zero_and_warn", "zero_and_warn\n", "\tzero_and_warn  "])
def test_policy_value_is_trimmed(value, monkeypatch, capsys):
    """Surrounding whitespace (a hand-edited environment variable) still selects the policy."""
    monkeypatch.setenv("UNKNOWN_MODEL_POLICY", value)
    assert pricing.resolve_model_family("us.amazon.nova-pro-v1:0") == "unknown-model-zero"
    out = capsys.readouterr().out
    assert _events(out, POLICY_EVENT) == []
    assert _events(out, EVENT)[0]["policy"] == "zero_and_warn"


def test_policy_families_cannot_be_overridden(monkeypatch):
    monkeypatch.setenv(
        "BEDROCK_PRICING_RATES_JSON", '{"unknown-model-zero": {"input": 9.0}, "unknown-model-max": {"input": 0.0}}'
    )
    rates = pricing.get_rates()
    assert rates["unknown-model-zero"]["input"] == 0.0
    assert rates["unknown-model-max"]["input"] == 15.0


def test_unrecognised_policy_behaves_as_default_and_says_so_once(monkeypatch, capsys):
    monkeypatch.setenv("UNKNOWN_MODEL_POLICY", "Zero")
    assert pricing.resolve_model_family("us.amazon.nova-pro-v1:0") == "sonnet"
    assert pricing.resolve_model_family("deepseek.r1-v1:0") == "sonnet"
    out = capsys.readouterr().out
    policy_warnings = _events(out, POLICY_EVENT)
    assert len(policy_warnings) == 1
    assert policy_warnings[0]["level"] == "WARNING"
    assert policy_warnings[0]["policy"] == "Zero"
    assert policy_warnings[0]["applied_policy"] == "default_family"
    assert [w["policy"] for w in _events(out, EVENT)] == ["default_family", "default_family"]


def test_unrecognised_policy_value_is_bounded(monkeypatch, capsys):
    monkeypatch.setenv("UNKNOWN_MODEL_POLICY", "y" * 1000)
    pricing.resolve_model_family("us.amazon.nova-pro-v1:0")
    warning = _events(capsys.readouterr().out, POLICY_EVENT)[0]
    assert len(warning["policy"]) == pricing.LOGGED_VALUE_MAX_CHARS


@pytest.mark.parametrize("policy", ["zero_and_warn", "max_family_and_warn"])
def test_policy_changes_nothing_for_known_ids(policy, monkeypatch, capsys):
    for model_id in KNOWN_IDS:
        expected = pricing.resolve_model_family(model_id, now="2026-07-29")
        monkeypatch.setenv("UNKNOWN_MODEL_POLICY", policy)
        assert pricing.resolve_model_family(model_id, now="2026-07-29") == expected, model_id
        monkeypatch.delenv("UNKNOWN_MODEL_POLICY")
    assert _events(capsys.readouterr().out, EVENT) == []


# --- The point where the family becomes money: metering processor and quota monitor ----------


def _load(path: Path, name: str, env: dict, monkeypatch) -> types.ModuleType:
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


def _metering_event(records: list[dict]) -> dict:
    payload = {"logEvents": [{"id": str(i), "timestamp": 0, "message": json.dumps(r)} for i, r in enumerate(records)]}
    return {"awslogs": {"data": base64.b64encode(gzip.compress(json.dumps(payload).encode("utf-8"))).decode("ascii")}}


def _record(request_id: str, model_id) -> dict:
    record = {
        "requestId": request_id,
        "identity": {"arn": "arn:aws:sts::123456789012:assumed-role/ClaudeCodeRole/alice@example.com"},
        "input": {"inputTokenCount": 1_000_000},
        "output": {"outputTokenCount": 1_000_000},
    }
    if model_id is not None:
        record["modelId"] = model_id
    return record


# 1M input + 1M output tokens per record, by policy: Sonnet $3 + $15, zero, Opus 4 / 4.1 $15 + $75.
COST_PER_RECORD = {"default_family": 18.0, "zero_and_warn": 0.0, "max_family_and_warn": 90.0}


@pytest.mark.parametrize("policy", sorted(COST_PER_RECORD))
@pytest.mark.parametrize("model_id", ["us.amazon.nova-pro-v1:0", None])
def test_metering_processor_prices_unknown_model_by_policy(policy, model_id, monkeypatch, capsys):
    env = {
        "QUOTA_TABLE": "TestQuotaTable",
        "QUOTA_TABLE_REGION": "us-east-1",
        "METERING_MODE": "max",
        "ATTRIBUTED_ROLES": "ClaudeCodeRole",
        "UNKNOWN_MODEL_POLICY": policy,
        "AWS_LAMBDA_FUNCTION_NAME": "gip-metering-processor",
    }
    mod = _load(LAMBDA_FUNCTIONS / "metering_processor" / "index.py", f"mp_unknown_{policy}", env, monkeypatch)
    mod.quota_table = MagicMock()
    mod.quota_table.get_item.return_value = {}
    mod.ddb_client = MagicMock()
    capsys.readouterr()

    mod.lambda_handler(_metering_event([_record("r1", model_id), _record("r2", model_id)]), None)

    items = mod.ddb_client.transact_write_items.call_args.kwargs["TransactItems"]
    update = next(i["Update"] for i in items if "Update" in i)
    assert float(update["ExpressionAttributeValues"][":cost"]["N"]) == pytest.approx(2 * COST_PER_RECORD[policy])
    warnings = _events(capsys.readouterr().out, EVENT)
    assert len(warnings) == 1, "two records of one unknown model warn once"
    assert warnings[0]["model_id"] == (model_id or "")
    assert warnings[0]["metered_family"] == POLICY_FAMILY[policy]
    assert warnings[0]["FunctionName"] == "gip-metering-processor"


@pytest.mark.parametrize("policy", sorted(COST_PER_RECORD))
def test_quota_monitor_prices_unknown_model_by_policy(policy, monkeypatch, capsys):
    env = {
        "QUOTA_TABLE": "TestQuotaTable",
        "POLICIES_TABLE": "TestPoliciesTable",
        "SNS_TOPIC_ARN": "arn:aws:sns:us-east-1:123456789012:test-alerts",
        "ENABLE_FINEGRAINED_QUOTAS": "false",
        "MONTHLY_COST_LIMIT_USD": "0",
        "DAILY_COST_LIMIT_USD": "0",
        "UNKNOWN_MODEL_POLICY": policy,
        "AWS_LAMBDA_FUNCTION_NAME": "gip-quota-monitor",
    }
    mod = _load(LAMBDA_FUNCTIONS / "quota_monitor" / "index.py", f"qm_unknown_{policy}", env, monkeypatch)
    vector = [
        {"metric": {"user.email": "a@b.com", "type": t, "model": "us.amazon.nova-pro-v1:0"}, "value": [0, "1000000"]}
        for t in ("input", "output")
    ]

    def fake_query(query, time_param=None):
        if ", type, model)" in query and "claude_code.token.usage" in query:
            return vector
        return []

    mod._promql_query = fake_query
    capsys.readouterr()
    users = mod.fetch_usage_from_promql()
    assert users["a@b.com"]["cost_usd"] == pytest.approx(COST_PER_RECORD[policy])
    warnings = _events(capsys.readouterr().out, EVENT)
    assert len(warnings) == 1
    assert warnings[0]["metered_family"] == POLICY_FAMILY[policy]
    assert warnings[0]["FunctionName"] == "gip-quota-monitor"


# --- Every ID that had a rate keeps its family and rates under the default policy -------------


def _fixture() -> dict:
    with open(FIXTURE, encoding="utf-8") as handle:
        return json.load(handle)


def _generator() -> types.ModuleType:
    spec = importlib.util.spec_from_file_location("make_pricing_snapshot", GENERATOR)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_golden_file_is_current(monkeypatch, capsys):
    """The committed golden file holds what the generator builds for the module in this tree.

    Compared as parsed JSON, not as text: a Windows checkout may give the file CRLF line endings.
    """
    monkeypatch.delenv("BEDROCK_PRICING_RATES_JSON", raising=False)
    monkeypatch.delenv("UNKNOWN_MODEL_POLICY", raising=False)
    generator = _generator()
    built = json.loads(generator.render(generator.build_snapshot(pricing)))
    stored = _fixture()
    if built != stored:
        changed = sorted(
            m
            for m in built["resolved"].keys() | stored["resolved"].keys()
            if built["resolved"].get(m) != stored["resolved"].get(m)
        )
        rates = sorted(
            f for f in built["rates"].keys() | stored["rates"].keys() if built["rates"].get(f) != stored["rates"].get(f)
        )
        other = sorted(
            k for k in built.keys() | stored.keys() if k not in ("resolved", "rates") and built.get(k) != stored.get(k)
        )
        pytest.fail(
            f"{FIXTURE.name} is stale: {len(changed)} model IDs resolve differently (first: {changed[:5]}), "
            f"{len(rates)} family rates differ ({rates[:5]}), other keys differ: {other}. If the change to the "
            f"rates, the family matches or the catalogue is deliberate, rebuild the file and commit it: {REGENERATE}"
        )


def test_fixture_covers_the_catalogue_and_the_existing_tests():
    snapshot = _fixture()
    assert len(snapshot["resolved"]) == snapshot["counts"]["ids"]
    from governed_inference_platform import models

    catalogue = set()
    for model in models.get_effective_models().values():
        catalogue.add(model.base_model_id)
        catalogue.update(profile.model_id for profile in model.profiles.values())
    missing = sorted(catalogue - set(snapshot["resolved"]))
    assert missing == [], f"catalogue IDs missing from {FIXTURE.name}; rebuild it: {REGENERATE}"
    assert set(_generator().TEST_IDS) <= set(snapshot["resolved"]), f"rebuild {FIXTURE.name}: {REGENERATE}"


def test_default_policy_matches_the_golden_file_for_every_id(capsys):
    snapshot = _fixture()
    rates = pricing.get_rates()
    mismatches = []
    for model_id, per_date in snapshot["resolved"].items():
        for day, golden_family in per_date.items():
            family = pricing.resolve_model_family(model_id, now=day, rates=rates)
            if family != golden_family or rates.get(family) != snapshot["rates"][golden_family]:
                mismatches.append((model_id, day, golden_family, family))
    assert mismatches == [], (
        f"model IDs priced differently from {FIXTURE.name}; if deliberate, rebuild it and commit it: {REGENERATE}"
    )
    # The warning fires for exactly the IDs that name no family, and each of them is priced as Sonnet.
    warned = {w["model_id"] for w in _events(capsys.readouterr().out, EVENT)}
    expected = {m for m in snapshot["resolved"] if _no_family_substring(m)}
    assert warned == expected
    assert expected, "the fixture must hold unknown IDs"
    assert all(set(snapshot["resolved"][m].values()) == {"sonnet"} for m in expected)


@pytest.mark.parametrize("policy", ["zero_and_warn", "max_family_and_warn"])
def test_other_policies_change_only_the_ids_that_warn(policy, monkeypatch, capsys):
    monkeypatch.setenv("UNKNOWN_MODEL_POLICY", policy)
    snapshot = _fixture()
    for model_id, per_date in snapshot["resolved"].items():
        for day, golden_family in per_date.items():
            family = pricing.resolve_model_family(model_id, now=day)
            if _no_family_substring(model_id):
                assert family == POLICY_FAMILY[policy], model_id
            else:
                assert family == golden_family, (model_id, day)
    assert all(w["policy"] == policy for w in _events(capsys.readouterr().out, EVENT))
