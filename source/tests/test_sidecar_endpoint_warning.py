# ABOUTME: Pins the packaging warning about a missing otel_collector_endpoint: given only for central monitoring
# ABOUTME: (also the mode of a profile without monitoring_mode), never for sidecar, which needs no endpoint

"""The "Monitoring consistency" check of `validate_profile_for_packaging`.

Central monitoring sends client telemetry to the collector endpoint that `gip deploy monitoring` creates, so a
central profile without `otel_collector_endpoint` gets a warning that says to deploy it. Sidecar monitoring sends
telemetry through the collector on each machine and uses no endpoint, and `gip deploy monitoring` refuses a sidecar
profile, so the warning must not be given for it.
"""

from types import SimpleNamespace

import pytest

from governed_inference_platform.cli.validators import validate_profile_for_packaging
from governed_inference_platform.config import Profile


def _profile(**overrides) -> SimpleNamespace:
    """A valid OIDC profile with monitoring on and no collector endpoint."""
    fields = {
        "effective_auth_type": "oidc",
        "auth_type": "oidc",
        "provider_domain": "company.okta.com",
        "oidc_issuer_url": None,
        "client_id": "0oa0000000000000000",
        "aws_region": "us-east-1",
        "allowed_bedrock_regions": None,
        "monitoring_enabled": True,
        "monitoring_mode": "sidecar",
        "otel_collector_endpoint": None,
        "cowork_config_delivery": "static",
        "quota_monitoring_enabled": False,
        "daily_enforcement_mode": "alert",
        "monthly_enforcement_mode": "alert",
        "quota_api_endpoint": None,
    }
    fields.update(overrides)
    return SimpleNamespace(**fields)


def _endpoint_warnings(profile) -> list:
    return [issue for issue in validate_profile_for_packaging(profile) if issue.field == "otel_collector_endpoint"]


def test_no_warning_for_sidecar_without_an_endpoint():
    assert _endpoint_warnings(_profile(monitoring_mode="sidecar")) == []


def test_sidecar_profile_has_no_issue_at_all():
    assert validate_profile_for_packaging(_profile(monitoring_mode="sidecar")) == []


def test_warning_for_central_without_an_endpoint():
    warnings = _endpoint_warnings(_profile(monitoring_mode="central"))

    assert len(warnings) == 1
    assert warnings[0].severity == "warning"
    assert "gip deploy monitoring" in warnings[0].message


def test_warning_for_a_profile_without_monitoring_mode():
    """A profile saved before monitoring_mode existed is central."""
    profile = _profile()
    del profile.monitoring_mode

    assert len(_endpoint_warnings(profile)) == 1


def test_warning_for_a_saved_profile_without_monitoring_mode():
    legacy = {
        "name": "legacy",
        "provider_domain": "company.okta.com",
        "client_id": "0oa0000000000000000",
        "credential_storage": "session",
        "aws_region": "us-east-1",
        "identity_pool_name": "gip-auth",
        "monitoring_enabled": True,
    }
    profile = Profile.from_dict(legacy)

    assert profile.monitoring_mode == "central"
    assert len(_endpoint_warnings(profile)) == 1


def test_no_warning_for_central_with_an_endpoint():
    profile = _profile(monitoring_mode="central", otel_collector_endpoint="https://telemetry.example.com")

    assert _endpoint_warnings(profile) == []


@pytest.mark.parametrize("mode", ["central", "sidecar"])
def test_no_warning_with_monitoring_off(mode):
    assert _endpoint_warnings(_profile(monitoring_enabled=False, monitoring_mode=mode)) == []
