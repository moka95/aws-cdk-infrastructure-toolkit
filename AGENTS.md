# AGENTS.md

Guidance for AI coding agents (OpenAI Codex, Claude Code, and others) working in this repository.

## Project
`cdk-infrastructure-toolkit`: security-conscious, cost-aware AWS CDK v2 constructs for Python plus
the Lambda runtime code they deploy. Import name: `cdk_toolkit`.

## Layout
- `src/cdk_toolkit/*.py` – constructs (one area per module: storage, database, compute, messaging,
  events, api, secrets, network, containers, iam, budgets, governance).
- `src/cdk_toolkit/patterns/` – Shopify webhook and restaurant order patterns.
- `src/cdk_toolkit/lambda_assets/toolkit_runtime/` – Lambda runtime code, deployed as top-level
  package `toolkit_runtime`. **Stdlib + boto3 only, relative imports only, import boto3 lazily.**
- `src/cdk_toolkit/runtime.py` – re-exports the runtime as `cdk_toolkit.runtime`.
- `tests/` – CDK assertion tests, cdk-nag checks over every example, moto-backed runtime tests.
- `examples/*/app.py` – synthesizable apps; synthetic data only.

## Commands
```sh
python3 -m venv .venv && source .venv/bin/activate && pip install --upgrade pip && pip install -r requirements-dev.lock -e ".[dev]"
export JSII_SILENCE_WARNING_UNTESTED_NODE_VERSION=1   # optional, quiets Node version warnings
ruff check .
pytest --cov=cdk_toolkit          # must stay >= 90% coverage
bandit -c pyproject.toml -r src examples
pip-audit
python -m build && twine check dist/*
```

## Rules
- Never deploy to AWS, call real AWS APIs, or require credentials in tests. Use moto.
- Never commit secrets, real shop domains, emails or customer data. Use `example.com`,
  `example-store.myshopify.com`. Keep `.secrets.baseline` limited to synthetic test values.
- Keep defaults secure: encryption, TLS-only policies, least-privilege grants, retained data.
  Weakening a default requires an explicit opt-in parameter, a test and documentation.
- Validate construct inputs at synth time (`ValueError` with an actionable message).
- cdk-nag: fix findings first. If an exception is genuinely intended, use
  `cdk_toolkit._nag.acknowledge(construct, rule_id, reason)` on the narrowest construct and add
  it to the table in `docs/security.md`.
- Add tests with every change (positive and negative). Keep examples passing cdk-nag.
- Update `CHANGELOG.md` and the relevant docs for user-visible changes.
- Do not claim production readiness, adoption or deployment results that were not verified.

## Review checklist for agents
1. Do all checks above pass locally?
2. Are IAM grants scoped to specific resources?
3. Are retries bounded, errors classified (permanent vs transient), and duplicates handled?
4. Are new costs (NAT, endpoints, KMS keys, Container Insights) documented?
