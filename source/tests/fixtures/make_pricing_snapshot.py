# ABOUTME: Builds pricing_base_families.json, the golden file of model ID -> rate family for shared/pricing.py
# ABOUTME: Run it after a deliberate rate or catalogue change; test_pricing_unknown_model.py fails while the file is stale

"""Write the golden file of pricing families that ``test_pricing_unknown_model.py`` compares against.

Usage, from ``source/`` (with BEDROCK_PRICING_RATES_JSON and UNKNOWN_MODEL_POLICY unset)::

    poetry run python tests/fixtures/make_pricing_snapshot.py

It resolves a fixed set of model IDs with the ``shared/pricing.py`` of the working tree on three fixed dates and
writes the family of each, and the rates of each family, to ``pricing_base_families.json`` next to this file.
After a deliberate change to a rate, a family match or the model catalogue, run it and commit the new file: the
diff of the JSON is the record, for review, of which model IDs changed family or rate.

The IDs: every base and inference-profile ID in the model catalogue (``governed_inference_platform.models``), the
model IDs used by the pricing, metering and monitor tests (``TEST_IDS``), a few IDs of other providers and the empty
ID (``OTHER_IDS``), and for each of those their bare, ``us.``, ``eu.``, ``apac.``, ``global.``, inference-profile
ARN and foundation-model ARN forms.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[1]
ROOT = SOURCE.parent
PRICING_FILE = ROOT / "deployment" / "infrastructure" / "lambda-functions" / "shared" / "pricing.py"
FIXTURE = HERE / "pricing_base_families.json"
REGENERATE = "cd source && poetry run python tests/fixtures/make_pricing_snapshot.py"

DATES = ("2025-11-30", "2026-07-29", "2027-02-01")
GEO_PREFIXES = ("us.", "eu.", "apac.", "global.", "jp.", "au.", "us-gov.", "ca.")
FORM_PREFIXES = ("us.", "eu.", "apac.", "global.")

# Model ID literals of test_pricing_openai.py, test_cost_quota_enforcement.py, test_metering_processor.py,
# test_quota_monitor_lambda.py and test_cache_savings.py when this file was written.
TEST_IDS = (
    "anthropic.claude-3-5-sonnet-20240620-v1:0",
    "anthropic.claude-3-haiku-20240307-v1:0",
    "arn:aws:bedrock:eu-central-1:123456789012:inference-profile/global.openai.gpt-6-sol",
    "arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/claude-sonnet-4-20250514",
    "arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/team-sonnet",
    "claude-opus-4-8",
    "eu.anthropic.claude-haiku-4-5-20251001-v1:0",
    "global.anthropic.claude-opus-4-7",
    "global.anthropic.claude-opus-4-8",
    "global.anthropic.claude-sonnet-5",
    "global.openai.gpt-5.5",
    "global.openai.gpt-5.6-luna",
    "global.openai.gpt-5.6-sol",
    "global.openai.gpt-6-astra",
    "global.openai.gpt-6-luna",
    "global.openai.gpt-6-sol",
    "global.openai.gpt-6.1-sol",
    "global.openai.gpt-7-sol",
    "global.openai.gpt-9-unreleased",
    "inference-profile/global.openai.gpt-6-sol",
    "openai.gpt-6-sol",
    "openai.gpt-oss-120b-1:0",
    "some-random-model",
    "us-gov.anthropic.claude-3-7-sonnet-20250219-v1:0",
    "us.anthropic.claude-3-5-sonnet-20241022-v2:0",
    "us.anthropic.claude-fable-5",
    "us.anthropic.claude-opus-4-1-20250805-v1:0",
    "us.anthropic.claude-opus-4-20250514-v1:0",
    "us.anthropic.claude-opus-4-5-20251101-v1:0",
    "us.anthropic.claude-opus-4-8",
    "us.anthropic.claude-sonnet-4-20250514-v1:0",
    "us.anthropic.claude-sonnet-4-5-20250929-v1:0",
    "us.anthropic.claude-sonnet-4-6-v1",
    "us.openai.gpt-5.4",
    "us.openai.gpt-5.6-terra",
    "us.openai.gpt-6-astra",
    "us.openai.gpt-6-sol",
    "us.openai.gpt-6.1-sol",
)
# Models the price table has no family for, and the empty ID (an invocation log record without modelId).
OTHER_IDS = (
    "us.amazon.nova-pro-v1:0",
    "amazon.nova-premier-v1:0",
    "us.meta.llama4-maverick-17b-instruct-v1:0",
    "mistral.mistral-large-2407-v1:0",
    "deepseek.r1-v1:0",
    "qwen.qwen3-coder-30b-a3b-v1:0",
    "cohere.command-r-plus-v1:0",
    "",
)


def load_pricing(path: Path = PRICING_FILE):
    """Import ``shared/pricing.py`` from ``path`` as its own module."""
    spec = importlib.util.spec_from_file_location("pricing_for_snapshot", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def catalogue_ids() -> set[str]:
    if str(SOURCE) not in sys.path:
        sys.path.insert(0, str(SOURCE))
    from governed_inference_platform import models

    ids = set()
    for model in models.get_effective_models().values():
        ids.add(model.base_model_id)
        ids.update(profile.model_id for profile in model.profiles.values())
    return ids


def _bare(model_id: str) -> str:
    tail = model_id.rsplit("/", 1)[-1]
    for prefix in GEO_PREFIXES:
        if tail.startswith(prefix):
            return tail[len(prefix) :]
    return tail


def model_ids(catalogue: set[str]) -> set[str]:
    ids = set()
    for seed in catalogue | set(TEST_IDS) | set(OTHER_IDS):
        ids.add(seed)
        if not seed or seed.startswith("arn:"):
            continue
        bare = _bare(seed)
        ids.add(bare)
        ids.update(prefix + bare for prefix in FORM_PREFIXES)
        ids.add(f"arn:aws:bedrock:us-east-1:123456789012:inference-profile/us.{bare}")
        ids.add(f"arn:aws:bedrock:us-east-1::foundation-model/{bare}")
    return ids


def build_snapshot(pricing=None) -> dict:
    """The golden file's content for ``pricing`` (default: the working tree's module), as a dict."""
    for name in ("BEDROCK_PRICING_RATES_JSON", "UNKNOWN_MODEL_POLICY"):
        if os.environ.get(name, "").strip():
            raise RuntimeError(f"unset {name} before building the pricing snapshot")
    pricing = pricing or load_pricing()
    catalogue = catalogue_ids()
    rates = pricing.get_rates()
    resolved = {}
    families = set()
    with contextlib.redirect_stdout(io.StringIO()):  # the module's own warnings are not part of the file
        for model_id in sorted(model_ids(catalogue)):
            per_date = {day: pricing.resolve_model_family(model_id, now=day, rates=rates) for day in DATES}
            families.update(per_date.values())
            resolved[model_id] = per_date
    pricing.reset_pricing_warnings()
    return {
        "regenerate": REGENERATE,
        "dates": list(DATES),
        "counts": {"catalogue_ids": len(catalogue), "test_ids": len(TEST_IDS), "ids": len(resolved)},
        "rates": {family: rates.get(family, rates[pricing.DEFAULT_FAMILY]) for family in sorted(families)},
        "resolved": resolved,
    }


def render(snapshot: dict) -> str:
    return json.dumps(snapshot, indent=1, sort_keys=True) + "\n"


def main() -> int:
    text = render(build_snapshot())
    # LF on every platform, so a rebuild on Windows does not rewrite every line of the file.
    with open(FIXTURE, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    print(f"wrote {FIXTURE.relative_to(ROOT)}: {json.loads(text)['counts']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
