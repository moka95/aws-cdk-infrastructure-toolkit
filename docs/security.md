# Security model

This document describes what the toolkit does to reduce risk and what remains your
responsibility. The toolkit has **not** had an external security audit.

## Defaults

| Area | Default |
| --- | --- |
| Encryption at rest | S3 SSE-S3 (or KMS), DynamoDB AWS-managed key (or CMK), SQS SSE-SQS, SNS KMS CMK with rotation, Secrets Manager KMS |
| Encryption in transit | S3, SQS and SNS resource policies deny non-TLS requests; S3 requires TLS 1.2+ |
| Least privilege | Lambda roles have no AWS managed policies; data access uses CDK grants scoped to specific resources (and S3 prefixes) |
| Public exposure | S3 Block Public Access; Fargate tasks without public IPs or ingress; API routes IAM-authenticated unless a reason is given |
| Secrets | Secrets Manager only; values never in templates, environment variables or logs; Shopify secret cached in memory for 5 minutes |
| Deployment identity | GitHub OIDC (no long-lived keys); exact repository/branch/environment subject match |
| Data retention | Stateful resources retained by default; `ProductionSafetyAspect` blocks deletable data in production |
| Abuse and cost | API throttling, Lambda reserved concurrency (Shopify receiver), budgets |
| Logging | JSON logs with retention; API access logs; VPC flow logs; payloads are not logged |

## Webhook authentication threat model (Shopify)

| Threat | Mitigation |
| --- | --- |
| Forged webhook | HMAC-SHA256 over raw bytes with the app secret; constant-time comparison |
| Replay of a captured webhook | De-duplication by `X-Shopify-Webhook-Id` within the idempotency TTL (7 days) |
| Another shop that installed the app | Optional `allowed_shop_domains` allowlist |
| Unexpected topics | Optional `allowed_topics` allowlist (unknown topics acknowledged and dropped) |
| Oversized bodies | 1 MiB limit (API Gateway HTTP API's payload limit is 10 MB) |
| Flood of unsigned requests | Stage throttling and reserved concurrency; add AWS WAF for public production use |
| Secret leakage via timing/logs | Constant-time compare across all secrets; no secrets or payloads logged |

Note: replay protection is bounded by the idempotency TTL. Shopify does not sign a timestamp,
so an older captured request could be replayed after the record expires. Consumers should
treat events idempotently (e.g. by Shopify resource ID and `updated_at`).

## cdk-nag

CI runs the cdk-nag **AWS Solutions** pack against every example. Synthesis fails on any
unacknowledged finding. The toolkit acknowledges these findings in code, each scoped to a
specific construct:

| Rule | Where | Reason |
| --- | --- | --- |
| AwsSolutions-L1 | `MonitoredFunction` (default runtime only) | Runtime is pinned to Python 3.13, which the runtime code is tested on; pass `runtime=` to choose a newer one. |
| AwsSolutions-IAM5 `Resource::*` | `MonitoredFunction` role | X-Ray `PutTraceSegments`/`PutTelemetryRecords` and VPC ENI actions only support `*`. |
| AwsSolutions-SQS3 | `EventBusWithArchive` target DLQ | The queue is itself a dead-letter queue. |
| AwsSolutions-SMG4 | `ManagedSecret` | Intended for third-party credentials rotated by the provider. |
| AwsSolutions-APIG4 | Routes with `authorization="none"` | Requires an explicit `unauthenticated_reason` (e.g. Shopify HMAC). |
| AwsSolutions-S1 | Shopify large-payload bucket | Short-lived claim-check objects; enable CloudTrail data events if object-level audit is needed. |
| AwsSolutions-IAM5 | Shopify receiver role | CDK grant helpers produce `s3:PutObject*`/`s3:Abort*` on one bucket prefix. |
| AwsSolutions-IAM5 | `GitHubOidcDeployRole` | Can only assume `cdk-<qualifier>-*` bootstrap roles. |

Examples add their own acknowledgements (demo bucket access logs, non-secret ECS environment
variable), visible in the example source.

## Scans run in CI

- `ruff` (including flake8-bandit `S` rules), `bandit` on `src/` and `examples/`
- `pip-audit` on installed dependencies
- `detect-secrets` against a reviewed baseline (`.secrets.baseline`, which contains only
  synthetic test placeholders)
- cdk-nag AWS Solutions checks via the test suite

## Your responsibilities

- Review `cdk diff` before every deployment and keep `aws-cdk-lib` updated.
- Restrict who can read logs, EventBridge archives and S3 payloads that may hold personal data.
- Configure alarm subscriptions; alarms without subscribers notify nobody.
- Consider AWS WAF, AWS Shield and API custom domains for public production endpoints.
- Report vulnerabilities privately as described in [SECURITY.md](../SECURITY.md).
