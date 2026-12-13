# Construct reference

Constructs validate common configuration errors at synth time. CDK and AWS still validate additional provider constraints; these checks do not replace sandbox testing.
Defaults are shown in parentheses.

## Storage and data

### `SecureBucket(scope, id, ...)`
| Parameter | Default | Notes |
| --- | --- | --- |
| `removal_policy` | `RETAIN` | Use `DESTROY` only for demo data; the bucket must be empty first. |
| `encryption_key` | `None` (SSE-S3) | KMS key enables SSE-KMS with an S3 bucket key. |
| `noncurrent_version_expiration_days` | `90` | Limits versioning storage growth. |
| `expiration_days` | `None` | Expire current objects, e.g. for temporary payloads. |
| `server_access_logs_bucket` / `_prefix` | `None` | Enable S3 server access logging. |
| `event_bridge_enabled` | `False` | Send S3 events to EventBridge. |

Always on: Block Public Access, ACLs disabled, deny non-TLS, require TLS 1.2+, abort incomplete
multipart uploads after 7 days. Exposes `.bucket`.

### `SecureTable(scope, id, ...)`
`partition_key` (`"id"`), `sort_key`, `time_to_live_attribute`, `removal_policy` (`RETAIN`),
`encryption_key` (AWS-managed key by default, or a customer-managed key), `deletion_protection` (on when
retained), `stream`. On-demand billing and point-in-time recovery are always on. Exposes `.table`.

### `IdempotencyTable(scope, id)`
Partition key `pk` and TTL attribute `expires_at`, matching
`cdk_toolkit.runtime.idempotency.IdempotencyStore`. Destroyed with the stack by default.

## Compute

### `MonitoredFunction(scope, id, *, code, handler, ...)`
| Parameter | Default |
| --- | --- |
| `runtime` | Python 3.13 |
| `architecture` | ARM64 |
| `memory_size` / `timeout_seconds` | 256 MiB / 30 s |
| `tracing` | Active (X-Ray) |
| `log_retention` | 1 month (dedicated log group, JSON format) |
| `reserved_concurrent_executions` | `None` |
| `alarm_topic` | `None`. When set, error and throttle alarms notify it. |
| `error_threshold` | `1` error per 5 minutes |
| `vpc`, `vpc_subnets`, `security_groups` | `None` |

The execution role has **no AWS managed policies**: it can write only to its own log group
(plus X-Ray and, in a VPC, ENI management). Exposes `.function`, `.role`, `.log_group`,
`.alarms`.

### `FargateWorkerService(scope, id, *, vpc, image, ...)`
`cpu` (256) / `memory_limit_mib` (512) are validated against Fargate combinations.
`desired_count` (1), `environment`, `secrets` (`ecs.Secret`), `command`, `cpu_architecture`
(X86_64), `vpc_subnets` (private with egress), `container_insights` (on, adds CloudWatch
cost), `log_retention`, `alarm_topic`. Read-only root filesystem, no public IP, no ingress,
circuit breaker with rollback, ECS Exec off. `scale_on_queue(queue, min_tasks=0, max_tasks=4,
messages_per_task=100)` adds step scaling and grants consume permissions.

## Messaging and events

### `NotificationTopic(scope, id, *, display_name=None, email_addresses=(), encrypted=True)`
KMS-encrypted (rotating key), TLS-only SNS topic whose key policy and topic policy allow
CloudWatch and AWS Budgets in the same account to publish. EventBridge SNS routing uses a dedicated role through `EventBusWithArchive.route_to_topic`. `notify_on(*alarms)`.

### `ResilientQueue(scope, id, ...)`
`visibility_timeout_seconds` (180), `max_receive_count` (5), `retention_days` (4),
`dlq_retention_days` (14, must be ≥ retention), `fifo`, `encryption_key`, `removal_policy` (`RETAIN`),
`max_message_age_alarm_seconds` (900), `alarm_topic`. Alarms: any message in the DLQ, and
oldest-message age. `add_consumer(fn, batch_size=10, max_batching_window_seconds=0,
max_concurrency=None)` enables `ReportBatchItemFailures` and **rejects a visibility timeout below
6× the function timeout plus the batching window**. FIFO batches stop after the first retryable failure. Batch sizes above 10 require a nonzero window (standard queues only). Timeout validation requires a `MonitoredFunction`; imported functions expose no timeout configuration here.

### `EventBusWithArchive(scope, id, *, event_bus_name=None, archive_retention_days=30, alarm_topic=None)`
`route_to_function`, `route_to_queue`, `route_to_topic` create rules whose targets have retry limits, a maximum event age and a shared DLQ with an alarm. Event bus/archive/DLQ default to `removal_policy=RETAIN`. Lambda routes also configure a function-wide asynchronous failure destination when none exists on the unqualified function. An existing async configuration must be reviewed separately; imported/qualified functions may require explicit configuration by their owner. EventBridge delivery success is separate from function execution success.

### `SecureHttpApi(scope, id, ...)`
HTTP API with a `$default` stage, throttling (50 rps / burst 100), JSON access logs and a 5xx
alarm. `add_lambda_route(path, methods, fn, authorization="iam", unauthenticated_reason=None,
integration_timeout_seconds=29)`. `authorization="none"` requires `unauthenticated_reason`.
`.url` returns the stage URL.

## Security, identity and cost

### `ManagedSecret(scope, id, *, description, encryption_key=None, removal_policy=RETAIN)`
Creates a secret with a random placeholder value. Put the real value with the AWS CLI after
deployment; never put secret values in CDK code. `grant_read(grantee)`.

### `SecureVpc(scope, id, *, max_azs=2, nat_gateways=1, cidr="10.0.0.0/16", ...)`
Flow logs (all traffic, retention set), restricted default security group, S3 and DynamoDB
gateway endpoints. `nat_gateways=0` gives isolated private subnets. `interface_endpoints` adds
PrivateLink endpoints (billed per AZ-hour). Exposes `.vpc`, `.private_subnets`.

### `GitHubOidcDeployRole(scope, id, *, repository, branches=("main",), environments=(), ...)`
Creates the GitHub OIDC provider (or reuses `oidc_provider_arn`) and a role whose trust policy
pins the audience and exact `sub` claims (no wildcards). The role can only assume
`cdk-<qualifier>-{deploy,file-publishing,image-publishing,lookup}-role-<account>-*` bootstrap roles. Bootstrap deployment permissions can be effectively administrative; this is a privileged CI identity, not a sandbox. Branch and environment subjects are alternatives (OR), not cumulative requirements. To require an environment only, pass `branches=[]`. Session length is 1 hour by default.

### `CostBudget(scope, id, *, monthly_limit_usd, email_addresses=(), topic=None, ...)`
Monthly cost budget with actual-spend alerts at 50/80/100% and a forecast alert at 100%. At most 10
emails and 5 notifications (AWS limits). Budgets alert; they do not stop spending.

## Governance

- `apply_standard_tags(scope, *, project, environment, owner, cost_center=None)`
- `add_guardrails(scope, *, production=False)`: hourly-cost warnings; with `production=True`,
  synthesis fails if a stateful resource (bucket, table, KMS key, secret, …) would be deleted with
  the stack or on update replacement.
- `add_cdk_nag(app)`: AWS Solutions rule pack as a CDK validation plugin (needs the `nag` extra).

## Runtime (`cdk_toolkit.runtime`)

| Module | Main API |
| --- | --- |
| `shopify` | `compute_hmac`, `verify_hmac(body, header, secrets)`, `parse_metadata(headers)`, `parse_signing_secrets` |
| `idempotency` | `IdempotencyStore(table).claim/complete/release/run_once` |
| `retry` | `call_with_retry(fn, attempts, base_delay, max_delay)`, `@retrying`, `is_transient_error` |
| `orders` | `validate_order(payload)`, `Order`, `OrderStatus`, `check_transition` |
| `batch` | `process_sqs_batch(event, handler, on_permanent_failure=...)`, `PermanentError` |
| `events` | `EventPublisher(bus, source).publish(detail_type, detail)` |
| `http` | `raw_body`, `json_body`, `headers`, `route_key`, `json_response` |
| `secrets` | `SecretCache(ttl_seconds=300).get(secret_id)` |

## Pattern behavior in 0.2.1

`RestaurantOrderPipeline` exposes `.outbox` and `.outbox_dispatcher`; status/creation events are
asynchronous, normally dispatched each minute, with stable event IDs and order versions.
`ShopifyWebhookIngestion(deduplicate_payloads=False)` optionally deduplicates exact bodies;
see the guide for the legitimate-identical-event tradeoff and unsigned-header limitations.
