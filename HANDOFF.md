> Historical v0.2.0 handoff. Claims below are superseded by the independent review in
> `docs/audit-2026-12-13.md`, particularly event delivery, privacy and replay guarantees.

# Handoff: v0.2.0

Date: 2026-12-13 · Repository: https://github.com/moka95/aws-cdk-infrastructure-toolkit

## 1. Completed tasks

**Phase 1: inspection**
- Requested archive `aws-cdk-infrastructure-toolkit-0.2.0-preview.zip` **was not found** on this
  Mac. `~/Downloads` holds two byte-identical copies of `aws-cdk-infrastructure-toolkit.zip`
  (SHA-1 `f645b645…`), and their contents are identical to the existing project folder (`diff -rq`
  shows no differences). No work was lost; there was nothing newer to merge.
- Baseline (v0.1.0): 3 constructs, 5 passing tests. Issues found: CI would fail on 4 ruff errors;
  deprecated license metadata; example synthesized to a temp dir; non-idempotent example handler;
  alarms without actions; Lambda role used an AWS managed policy; no cdk-nag, Bandit, pip-audit
  or secret scanning; 12 of the 16 requested modules missing.
- Created `AGENTS.md` and `CLAUDE.md`.

**Phase 2: implementation** (all in `src/cdk_toolkit/`)
S3 `SecureBucket` · DynamoDB `SecureTable`/`IdempotencyTable` · Lambda + CloudWatch
`MonitoredFunction` · API Gateway `SecureHttpApi` · SQS/DLQ `ResilientQueue` · SNS
`NotificationTopic` · EventBridge `EventBusWithArchive` · Secrets Manager `ManagedSecret` · VPC
`SecureVpc` · ECS Fargate `FargateWorkerService` · IAM `GitHubOidcDeployRole` · Budgets
`CostBudget` · governance aspects and cdk-nag · patterns `ShopifyWebhookIngestion` and
`RestaurantOrderPipeline` · runtime (Shopify HMAC, idempotency, retries, order model, batch
handling, EventBridge publishing, secret cache). Four synthesizable examples.

**Phases 3–5:** tests, scans, documentation, public repository, CI, Dependabot, topics, private
vulnerability reporting, release workflow, PyPI trusted-publishing workflow, and the profile
README (https://github.com/moka95/moka95).

**Phase 6:** eligibility review and a draft application in `CODEX_APPLICATION_DRAFT.md`
(local only, git-excluded, **not submitted**).

## 2. Actual test results

| Check | Local (macOS, Python 3.13, Node 26) | GitHub Actions (ubuntu, Node 22) |
| --- | --- | --- |
| `pytest` | 146 passed | 146 passed on 3.11, 3.12, 3.13 |
| Coverage | 94.66% (branch), threshold 90% | same gate |
| cdk-nag AWS Solutions on 4 examples | pass (0 unacknowledged findings) | pass |
| Example synthesis | 4/4 | 4/4 |
| `python -m build` + `twine check --strict` | pass | pass |
| Clean-venv install + synth | pass (Python 3.11) | pass (Python 3.13) |
| Lambda-style handler import from synthesized asset | pass | – |

The first CI run surfaced one flaky test: moto's DynamoDB isn't atomic across threads, so the
race test saw two winners. That was fixed in the test (mock calls serialized to match DynamoDB's
atomic conditional writes); the library code was unchanged. A second run failed only because the
secrets baseline line numbers had moved, and was fixed by refreshing the baseline. The final
CI run on `main` is all green:
https://github.com/moka95/aws-cdk-infrastructure-toolkit/actions/runs/49099920897

## 3. Security scan results

| Tool | Result |
| --- | --- |
| Ruff (incl. flake8-bandit `S` rules) | 0 findings |
| Bandit 1.9.4 on `src/` + `examples/` (2,616 LOC) | 0 issues at any severity |
| pip-audit | No known vulnerabilities in installed dependencies |
| detect-secrets 1.5.0 (all tracked files) | 5 hits, all synthetic test placeholders (`"testing"`, `"synthetic-test-secret"`), recorded in `.secrets.baseline` |
| Manual grep for AWS/GitHub/Shopify keys, private keys, personal contact information and business identifiers | none found |
| cdk-nag 3.1.0 AWS Solutions | clean; 8 narrowly scoped, justified acknowledgements listed in `docs/security.md` |

Privacy: commits use the GitHub noreply address `12686783+moka95@users.noreply.github.com`
(your global git config has a Gmail address that was **not** published). With your approval,
the published files contain your name "Mohamad Karakeh" (LICENSE, package author, README).

## 4. Architectural decisions

See `docs/architecture.md` for details. Summary:
- HTTP API instead of REST API: cheaper, and access logs need no account-wide role. Trade-off: no WAF,
  usage plans or request validators yet.
- IAM auth by default. Unauthenticated routes require a written reason (Shopify uses HMAC).
- Lambda roles without AWS managed policies; Python 3.13 on ARM64 by default.
- Customer-managed KMS key on notification topics, because AWS services can't publish to topics
  encrypted with the AWS-managed SNS key.
- Runtime limited to stdlib + boto3: no Docker or bundling, and it's importable as `cdk_toolkit.runtime`.
- Orders: exactly-once persistence with an `event_published` flag, so no events are lost;
  permanent vs transient error split; no personal data stored.
- Data retained by default; `ProductionSafetyAspect` fails synthesis if production data would be deleted.
- cdk-nag 3 is used as a CDK validation plugin, since v3 is no longer an Aspect.

## 5. Release information

- Version **0.2.0**, tag `v0.2.0`. The release workflow runs tests, builds the sdist and
  wheel, writes `SHA256SUMS`, and creates a GitHub **pre-release** (0.x) with the artifacts and
  generated notes.
- Package name `cdk-infrastructure-toolkit` was **available on PyPI** as of 2026-12-13. It has
  **not been published** there.

## 6. Remaining blockers / actions for you

1. **PyPI** (needs your PyPI account): add a pending trusted publisher (instructions at the top
   of `.github/workflows/publish-pypi.yml`), create the GitHub environment `pypi` with yourself
   as required reviewer, then run the "Publish to PyPI" workflow with tag `v0.2.0`.
2. **Pin the repository** on your profile: GitHub has no API for this. Go to Profile →
   "Customize your pins".
3. **No AWS deployment was performed** (as instructed). Deployment behaviour (IAM at runtime,
   Shopify end-to-end delivery, alarm notifications) is validated only by synthesis, cdk-nag and
   moto. Do a sandbox deployment before any production claims (`docs/deployment.md`).
4. **Codex for Open Source**: review `CODEX_APPLICATION_DRAFT.md`. The project currently meets
   the maintainer and open-source criteria but has **no adoption yet**. The draft recommends
   building usage evidence before applying.
5. Optional: enable branch protection on `main` (require the CI checks).
6. `PROFILE_README.example.md` is still in the project folder but excluded from git; its content
   now lives in the `moka95/moka95` profile repository.

## 7. Instructions for independent review by OpenAI Codex

Give Codex this repository and the prompt below. It is self-contained and assumes no trust in
this handoff.

> Review `moka95/aws-cdk-infrastructure-toolkit` independently. Read `AGENTS.md` first.
> 1. Set up: `python3 -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"` (Node 20+).
> 2. Reproduce: `ruff check .`, `pytest --cov=cdk_toolkit`, `bandit -c pyproject.toml -r src examples`,
>    `pip-audit`, `python -m build && twine check dist/*`. Report any difference from HANDOFF.md §2–3.
> 3. Security review, focusing on: `toolkit_runtime/shopify.py` and `handlers/shopify_webhook.py`
>    (HMAC over raw bytes, constant time, error responses, replay window); `idempotency.py`
>    (lease/TTL race conditions, token checks); `handlers/order_processor.py` (exactly-once
>    persistence, lost-event window); IAM in synthesized templates (`python examples/*/app.py`,
>    inspect `AWS::IAM::Policy` statements for over-broad grants); every
>    `acknowledge(...)` call vs `docs/security.md`.
> 4. Check that the docs match the code (defaults in `docs/constructs.md`, routes and responses in the guides).
> 5. Do **not** deploy to AWS or use real credentials. Report findings as file:line, severity,
>    failure scenario and a suggested fix. Do not open PRs without the maintainer's approval.
