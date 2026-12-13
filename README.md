# AWS CDK Infrastructure Toolkit

[![CI](https://github.com/moka95/aws-cdk-infrastructure-toolkit/actions/workflows/ci.yml/badge.svg)](https://github.com/moka95/aws-cdk-infrastructure-toolkit/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)
![Status](https://img.shields.io/badge/status-alpha-orange)

Security-conscious, cost-aware **AWS CDK constructs for Python**, together with the **tested Lambda
runtime code** they deploy. It is built for small teams running e-commerce and restaurant workloads
who want production-style defaults without assembling 15 services by hand.

> **Status: alpha (0.2.1).** The included examples and runtime paths are tested, synthesized and checked with cdk-nag in
> CI, but the toolkit **has not been deployed to or load-tested in a real AWS account by the
> maintainer**, and has no independent human security certification. An independent automated review and its limits are documented in [the audit report](docs/audit-2026-12-13.md). Review the generated CloudFormation
> (`cdk diff`) and test in a sandbox account before using it with real data.

## Why this toolkit

Most CDK construct libraries stop at infrastructure. The hard bugs in event-driven systems live in
the code that runs on it: verifying a webhook signature over the *raw* body, de-duplicating
retried deliveries, not losing an event when a Lambda crashes between two writes, not retrying a
poison message forever. This toolkit ships both halves and tests them together:

| What | How it helps |
| --- | --- |
| **Infrastructure + runtime in one package** | Patterns deploy handler code from `cdk_toolkit.runtime` (stdlib + boto3 only, no bundling or Docker). The same code is importable in your own Lambdas. |
| **Shopify webhook ingestion** | Constant-time HMAC verification over raw bytes, secret rotation, shop and topic allowlists, delivery-ID deduplication (optional body-hash mode), claim-check for large payloads, EventBridge fan-out. |
| **Generic restaurant order pipeline** | Validated orders in integer minor units, an explicit status state machine with optimistic concurrency, conditional persistence, and a transactional outbox for `order.received` / `order.status_changed` events. Free text can contain personal data. |
| **Idempotency, retries and error handling** | DynamoDB leases with TTL, capped exponential backoff with full jitter, SQS partial batch failures that separate permanent and transient errors, EventBridge `FailedEntryCount` checks. |
| **Misconfiguration caught at synth time** | For example: SQS visibility timeout shorter than 6× the consumer timeout, invalid Fargate CPU/memory pairs, wildcard GitHub OIDC subjects, unauthenticated API routes without a stated reason. |
| **cdk-nag clean by default** | All examples pass the AWS Solutions rule pack in CI. Every exception is narrow and has a written reason (see [docs/security.md](docs/security.md)). |
| **Cost guardrails** | AWS Budgets alerts, hourly-cost warnings for NAT gateways and endpoints, Graviton Lambdas, on-demand DynamoDB, lifecycle rules for versioned buckets. |

If you already use [Powertools for AWS Lambda](https://docs.powertools.aws.dev/lambda/python/),
its idempotency and batch utilities are more featureful than the minimal versions here. This
toolkit's runtime exists so the patterns work with no extra dependencies.

## What is included

| Area | Construct / module |
| --- | --- |
| S3 | `SecureBucket`: private, TLS 1.2+ only, versioned, owner-enforced, lifecycle rules, optional KMS |
| DynamoDB | `SecureTable`, `IdempotencyTable`: on-demand, PITR, deletion protection when retained |
| Lambda + CloudWatch | `MonitoredFunction`: scoped role, JSON logs, X-Ray, ARM64, error and throttle alarms |
| SQS + DLQ | `ResilientQueue`: DLQ, SSE, TLS only, DLQ and backlog-age alarms, safe consumer wiring |
| SNS | `NotificationTopic`: KMS-encrypted topic that CloudWatch, EventBridge and Budgets can publish to |
| EventBridge | `EventBusWithArchive`: archive and replay, targets with retries plus a DLQ and alarm |
| API Gateway | `SecureHttpApi`: HTTP API, IAM auth by default, throttling, JSON access logs, 5xx alarm |
| Secrets Manager | `ManagedSecret`: generated placeholder, value never in templates |
| VPC | `SecureVpc`: flow logs, restricted default SG, free S3/DynamoDB endpoints, optional NAT |
| ECS Fargate | `FargateWorkerService`: private, read-only root FS, circuit breaker, queue-based scaling |
| IAM | `GitHubOidcDeployRole`: keyless GitHub Actions deploys that can only assume CDK bootstrap roles |
| AWS Budgets | `CostBudget`: monthly actual and forecast alerts to email and/or SNS |
| Governance | `apply_standard_tags`, `add_guardrails` (cost warnings, production deletion check), `add_cdk_nag` |
| Patterns | `ShopifyWebhookIngestion`, `RestaurantOrderPipeline` |
| Runtime | `cdk_toolkit.runtime.{shopify, idempotency, retry, orders, batch, events, http, secrets}` |

See [docs/constructs.md](docs/constructs.md) for parameters and defaults, and
[docs/architecture.md](docs/architecture.md) for diagrams.

## Installation

Requirements: Python 3.11–3.13, aws-cdk-lib >= 2.279, and Node.js 22+ (needed by the CDK's jsii runtime). AWS
credentials are **not** needed to install, test or synthesize.

```sh
# From PyPI (once a release is published there)
pip install cdk-infrastructure-toolkit

# From GitHub today
pip install "git+https://github.com/moka95/aws-cdk-infrastructure-toolkit.git@v0.2.1"

# With cdk-nag support
pip install "cdk-infrastructure-toolkit[nag]"
```

## Quick start

```python
from aws_cdk import App, Stack
from cdk_toolkit import (
    CostBudget, NotificationTopic, ShopifyWebhookIngestion, add_guardrails, apply_standard_tags,
)

app = App()
stack = Stack(app, "ShopIntegration")
apply_standard_tags(stack, project="my-shop", environment="dev", owner="platform")
add_guardrails(stack)

alerts = NotificationTopic(stack, "Alerts", email_addresses=["ops@example.com"])
shopify = ShopifyWebhookIngestion(
    stack, "Shopify",
    allowed_topics=["orders/create", "orders/paid"],
    allowed_shop_domains=["example-store.myshopify.com"],
    alarm_topic=alerts.topic,
)
CostBudget(stack, "Budget", monthly_limit_usd=25, topic=alerts.topic)
app.synth()
```

Use the runtime directly in your own Lambda code:

```python
from cdk_toolkit.runtime.idempotency import IdempotencyStore
from cdk_toolkit.runtime.retry import call_with_retry

store = IdempotencyStore("my-idempotency-table")
# fn must tolerate retries. Use the payment provider's idempotency key for real charges.
result, was_duplicate = store.run_once("demo#job-1", lambda: {"processed": True})
```

## Examples

All examples use synthetic data and placeholder values (`example.com`, `example-store.myshopify.com`).

| Example | Shows |
| --- | --- |
| [`examples/serverless`](examples/serverless/app.py) | Bucket, table and an idempotent worker with scoped grants |
| [`examples/shopify_webhooks`](examples/shopify_webhooks/app.py) | Shopify → HTTP API → verifier → EventBridge → consumer |
| [`examples/restaurant_orders`](examples/restaurant_orders/app.py) | Order API → SQS → processor → DynamoDB → kitchen notifications, plus a budget |
| [`examples/fargate_worker`](examples/fargate_worker/app.py) | Private VPC, queue-scaled Fargate worker, Secrets Manager, GitHub OIDC role |

```sh
python examples/restaurant_orders/app.py          # synthesizes only, deploys nothing
npx aws-cdk@2 synth --app "python examples/restaurant_orders/app.py"
```

Deployment creates billable resources. Read [docs/deployment.md](docs/deployment.md) first.

## Development

```sh
python3 -m venv .venv && source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements-dev.lock -e ".[dev]"
ruff check .
pytest --cov=cdk_toolkit            # CDK assertions, cdk-nag, moto-backed runtime tests
bandit -c pyproject.toml -r src examples
pip-audit
python -m build && twine check dist/*
```

## Documentation

- [Architecture and diagrams](docs/architecture.md)
- [Construct reference](docs/constructs.md)
- [Shopify webhooks guide](docs/shopify-webhooks.md)
- [Restaurant orders guide](docs/restaurant-orders.md)
- [Security model and cdk-nag acknowledgements](docs/security.md)
- [Optional sandbox deployment](docs/deployment.md)
- [Contributing](CONTRIBUTING.md) · [Security policy](SECURITY.md) · [Changelog](CHANGELOG.md) · [Roadmap](ROADMAP.md)

## License

[MIT](LICENSE) © 2026 Mohamad Karakeh
