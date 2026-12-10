# ADR-0013: Legacy Python credential provider — deprecate in place, do not remove

Status: Proposed · Date: 2026-07-08

## Context

Two credential-process implementations coexist: the Go default since June 2026
(`source/go/cmd/credential-process/`) and the original Python module
(`source/credential_provider/__main__.py`, ~119KB). An audit of every
consumer decided the deprecation path.

## Evidence: still shipped, still load-bearing

1. `gip package --legacy` builds from the Python module via PyInstaller/Nuitka
   (`source/governed_inference_platform/cli/commands/package.py:335-337,1488,1582,1681,1777`).
2. Missing/old Go (<1.24) silently falls back to the legacy build — no flag
   needed (`package.py:343-358`). Admin machines without Go ship Python today.
3. Poetry packages it and declares the `credential-provider` entry point
   (`source/pyproject.toml:22,29`).
4. CodeBuild compiles it for Windows (Nuitka) and Linux x64/arm64 (PyInstaller)
   (`deployment/infrastructure/codebuild-windows.yaml:176,257,333`).
5. ~15 test files import or inspect it; parity contracts pin Go and Python to
   the same behavior (`source/tests/test_credential_process_contract.py`,
   `test_mcp_auth_header.py`, `test_quota_warning_parity.py`). Go code cites it
   as the behavioral reference (`source/go/internal/oidc/confidential.go:42`,
   `source/go/internal/config/config.go:85`).

## Decision

Deprecate in place. No removal, no file moves, no behavior change.
Docstring deprecation note + ARCHITECTURE.md/CHANGELOG mentions only.
Feature freeze: new credential-process features land in Go first; the Python
module receives only security fixes and parity-test upkeep.
Parity obligation: while both ship, contract suites run against both; breaking
Go/Python parity is a regression even if the Go side alone is correct.

## Removal conditions

Removing `source/credential_provider/` is proposable only when all of: (1) the
`--legacy` flag and the Go-missing fallback in `package.py` are gone; (2) Go covers every
auth mode (OIDC secret + certificate, IDC, passthrough) for two consecutive
releases with no parity divergence; (3) parity tests are re-anchored to golden
fixtures so the suite survives deletion. Until then the module ships as-is.

## Alternatives considered

- **Delete now** — rejected: shipped on two paths, ~15 importing test files,
  and admins without Go would lose their build.
- **Stop packaging, keep source** — rejected: structural change to the build
  paths; the fallback exists for admins without Go.
- **Runtime stderr deprecation warning** — rejected: SDKs surface
  credential_process stderr on failure paths; changes observable behavior.
