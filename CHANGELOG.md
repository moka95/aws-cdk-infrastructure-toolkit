# Changelog

All notable changes are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/) (0.x: minor versions may contain breaking changes).

## Unreleased

### Security
- Require owner approval before GitHub release publication, and document main-branch CI/PR
  enforcement, immutable owner-created version tags and protected publishing environments.

## [0.2.1] - 2026-12-13

### Fixed
- Order creation/status mutations now atomically persist durable outbox records. A scheduled
  dispatcher publishes them and deletes only successful entries; stable event IDs and versions
  support idempotent consumers. Recovery preserves v0.2.0 pending creation events on redelivery.
- EventBridge SNS publishing uses an account/bus-bound role instead of an incompatible KMS
  service-principal condition. Lambda targets also receive an async execution failure destination.
- Escaped JSON size is checked before inline webhook publication and order persistence; oversized
  webhook entries use claim checks. Strict identifiers and nested order fields reject malformed data.
- FIFO batches stop after a retryable failure. SQS visibility validation includes batching windows;
  invalid batch settings, silent budget notifications and the smallest scaling threshold are fixed.
- Production guardrails check replacement deletion, and queues/bus/archives are retained by default.
- Package minimum CDK version now matches tested validation APIs (2.279+).

### Security and release validation
- Narrowed Shopify data grants and bootstrap-role assumption patterns; malformed non-ASCII HMAC
  headers are rejected. Optional body-hash deduplication mitigates changed-ID replay, with its
  legitimate-identical-delivery tradeoff documented. Unsigned metadata remains a trust limitation.
- Pinned Actions and tested development dependencies; disabled persisted checkout credentials;
  publishing validates version tags, source ancestry, tests, scans and clean wheel installation.
- Removed unsupported exactly-once/PII/replay/WAF claims and local business labels from the current
  handoff. Historical Git objects are unchanged; local application drafts are explicitly excluded.
- Added independent failure/concurrency regressions and an audit report. No AWS deployment,
  production change or application submission was performed.

### Upgrade notes
- Creation/status notifications are asynchronous, normally dispatched every minute. Add the outbox
  resources and handler environment/grants together. Standalone runtimes require `OUTBOX_TABLE`.
- Consumers must tolerate duplicates, delayed events and reordering. See the order guide for
  legacy pending-record recovery, retention, operational limits and additional scan costs.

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
