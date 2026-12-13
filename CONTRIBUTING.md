# Contributing

Thanks for your interest! Bug reports, documentation fixes and focused improvements are welcome.

## Before you start
- For anything larger than a small fix, open an issue first to agree on the approach.
- Never include credentials, real customer data, real shop domains or proprietary code. Use
  synthetic values such as `example.com` and `example-store.myshopify.com`.

## Development setup

```sh
python3 -m venv .venv && source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements-dev.lock -e ".[dev]"
```

Node.js 22+ is required by the CDK's jsii runtime. No AWS credentials are needed.

## Checks (all must pass)

```sh
ruff check .
pytest --cov=cdk_toolkit         # includes cdk-nag checks on every example
bandit -c pyproject.toml -r src examples
pip-audit
detect-secrets-hook --baseline .secrets.baseline $(git ls-files)
python -m build && twine check dist/*
```

## Guidelines
- Secure and cost-aware defaults; anything that weakens a default must be opt-in and documented.
- Validate construct inputs at synth time with clear `ValueError` messages.
- Every new construct needs CDK assertion tests, including negative tests. Runtime code needs
  unit tests and, where it calls AWS, moto-backed tests.
- New cdk-nag acknowledgements must be narrowly scoped, include a reason, and be listed in
  `docs/security.md`.
- Runtime code (`src/cdk_toolkit/lambda_assets/toolkit_runtime`) may only depend on the standard
  library and boto3, and must use relative imports.
- Update `CHANGELOG.md` and docs with user-visible changes.

## Pull requests
Use the PR template: describe the change, why it is needed, validation performed, and security
and cost impact. A maintainer review is required before merging.
