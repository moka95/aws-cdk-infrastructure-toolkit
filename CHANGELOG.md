# Changelog

All notable changes are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/) (0.x: minor versions may contain breaking changes).

## [0.2.0] - 2026-12-13

### Added
- Constructs: `SecureHttpApi`, `ResilientQueue`, `NotificationTopic`, `EventBusWithArchive`,
  `ManagedSecret`, `SecureVpc`, `FargateWorkerService`, `GitHubOidcDeployRole`, `CostBudget`,
  `IdempotencyTable`.
- Patterns: `ShopifyWebhookIngestion` (HMAC verification, de-duplication, claim check,
  EventBridge) and `RestaurantOrderPipeline` (validated orders, state machine, exactly-once
  persistence, kitchen notifications).
- Runtime package `cdk_toolkit.runtime` (deployed as `toolkit_runtime`): Shopify verification,
  DynamoDB idempotency with leases, retries with jitter, SQS partial batch handling, EventBridge
  publishing with failure checks, cached secrets, API Gateway helpers.
- Governance: `apply_standard_tags`, `add_guardrails` (`CostAwarenessAspect`,
  `ProductionSafetyAspect`), `add_cdk_nag` (cdk-nag 3 validation plugin).
- Examples: Shopify webhooks, restaurant orders, Fargate worker.
- 146 automated tests (CDK assertions, cdk-nag on all examples, moto-backed handler tests).
- CI: lint, Bandit, pip-audit, detect-secrets, tests with coverage on Python 3.11–3.13, package
  build and clean-install check. Release workflow and PyPI trusted-publishing workflow.
- Documentation: architecture diagrams, construct reference, guides, security model.

### Changed
- `MonitoredFunction`: Python 3.13 and ARM64 by default, X-Ray tracing, JSON logs, dedicated
  role without AWS managed policies, throttle alarm, optional alarm topic and reserved concurrency.
- `SecureBucket`: TLS 1.2 minimum, ACLs disabled, lifecycle rules, optional KMS and access logs.
- `SecureTable`: sort key, TTL, CMK and deletion protection (on when retained).
- Example worker is now idempotent.
- Packaging: SPDX license metadata, Python ≥ 3.11, `nag` and `dev` extras, `py.typed`.

### Fixed
- CI lint failures (import ordering) present in 0.1.0.
- Deprecated `project.license` table format in `pyproject.toml`.

## [0.1.0] - 2026-12-13

- Initial `SecureBucket`, `SecureTable` and `MonitoredFunction` constructs, example and tests.
  Not published as a release.
