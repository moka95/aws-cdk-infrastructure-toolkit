# Security model

This alpha toolkit has been reviewed independently with code inspection, synthetic failure tests,
synthesis and static checks. It has **not** been certified by a human security assessor or validated
in a deployed AWS account. See [audit scope and findings](audit-2026-12-13.md).

| Area | Defaults and limits |
| --- | --- |
| At rest | S3 SSE-S3 (optional CMK), DynamoDB AWS-managed key (optional CMK), SQS SSE-SQS, SNS rotating CMK, Secrets Manager encryption |
| In transit | S3/SQS/SNS deny non-TLS; S3 requires TLS 1.2+ |
| IAM | `MonitoredFunction` roles use scoped inline data permissions. X-Ray/VPC control-plane actions need resource wildcards. Bootstrap deploy identities can be highly privileged. |
| Public exposure | Private buckets; Fargate has no public IP or ingress. APIs use IAM except explicitly documented HMAC routes. IAM permissions must implement your tenant/route access boundaries. |
| Secrets | Secret values are fetched from Secrets Manager and cached for five minutes; generated values are placeholders. Callers remain responsible for avoiding secrets in arbitrary construct environment inputs. |
| Retention | Orders, outbox, buckets, queues, buses and archives default to retain on deletion/replacement. Logs and the idempotency table have documented destroy defaults. TTL/lifecycle/queue/archive expiration still apply. |
| Events | Durable order outbox removes mutation/publication dual writes. Delivery remains at least once, can be reordered and depends on operators responding before downstream retention expires. |
| Cost and abuse | API throttling, Shopify reserved concurrency, optional alerting and budgets. Budgets do not stop spending. |
| Personal data | Free text, metadata, Shopify bodies and archives can contain PII. There is no PII detector or redaction layer. |

## Shopify trust boundary

Only the body is signed. Header-based shop/topic allowlists and delivery-ID deduplication are not
cryptographic authorization or comprehensive replay protection. The optional payload-hash mode
can suppress both changed-ID replays and legitimate identical deliveries; it is not enabled by
default. See [webhook guide](shopify-webhooks.md). Authenticate business identity using signed
content or authoritative state before acting, and separate receiver secrets across trust domains.

There is no durable webhook inbox. Cloud/API latency can exceed Shopify's deadline and retries
are finite. Use reconciliation for missed notifications. Secret caching/rotation, claim-check
retention and downstream idempotency require operational configuration.

## IAM and AWS service policies

CloudWatch/Budgets SNS and KMS grants are constrained to the account. EventBridge SNS targets use
a dedicated role whose trust is restricted to the owning account and rules on this bus. The role
has publish access to its target topic and data-key/decrypt access to that topic's key. This avoids
unsupported source-account/source-ARN conditions on EventBridge-to-SNS KMS service grants.

Lambda EventBridge targets have two failure boundaries: delivery to Lambda, and execution after
Lambda accepts an asynchronous invocation. The helper configures an asynchronous failure
destination when the unqualified function has none. Existing/qualified/imported function async
configuration requires separate review. Configuring a destination affects every async source of
that function; share functions only with deliberate failure-handling semantics.

The GitHub deploy role matches exact OIDC subjects and limits assumption to the qualifier's four
standard bootstrap role types in the account. Default CDK bootstrap permissions may include
administrative deployment rights. Branch/environment subjects are OR alternatives; set `branches=[]` to require environment-only access. Protect branches, environments, tag creation and workflow changes.

## cdk-nag exception review

The original release documented eight categories. Each was reviewed against source and synthesized
policies. Shopify's broad role-wide exception was narrowed, and one action-specific exception was
added for the dedicated SNS publishing role. These exceptions are not a security certification.

| Rule / scope | Review and remaining responsibility |
| --- | --- |
| `AwsSolutions-L1`, default `MonitoredFunction` only | Python 3.13 is a supported, tested runtime; the rule requests the newest runtime. Track runtime support and updates. |
| `AwsSolutions-IAM5[Resource::*]`, monitored role | X-Ray/ENI control-plane APIs need wildcard resources. VPC ENI access is broader than data grants; callers must review future role extensions. |
| `AwsSolutions-SQS3`, EventBridge target DLQ | A DLQ does not need another DLQ. Its finite 14-day retention still needs operational response. |
| `AwsSolutions-SMG4`, managed third-party secret | Provider-issued secrets are rotated externally. The toolkit neither rotates nor verifies provider values. |
| `AwsSolutions-APIG4`, explicit anonymous routes | Shopify uses body HMAC. The required explanation does not itself enforce authentication in arbitrary custom handlers. |
| `AwsSolutions-S1`, Shopify payload bucket | Accepted audit-logging tradeoff for temporary payloads; storage may contain PII. Enable data events/access logging when required. |
| Shopify role `AwsSolutions-IAM5[Resource::<bucket>.Arn/shopify/*]` | Now only `s3:PutObject` on that prefix; broad `PutObject*`/`Abort*` and role-wide suppression removed. |
| `AwsSolutions-IAM5`, GitHub bootstrap-assumption role | Four named bootstrap role patterns in this account; regional suffix remains wildcard. Treat resulting deployment access as privileged. |
| `AwsSolutions-IAM5[Action::kms:GenerateDataKey*]`, SNS target publisher only (new) | CDK `grant_publish` supplies data-key actions on the one topic key, with no resource wildcard. Publisher trust is account/bus-bound. |

Examples separately acknowledge synthetic demo bucket logging/prefix grants and a non-secret ECS
queue URL. Their exceptions were also inspected. The examples exercise only their configurations;
custom combinations still need review. The negative nag test confirms the validator actually fails
on an insecure fixture.

## Scans and operational responsibilities

CI runs Ruff, Bandit, pip-audit, detect-secrets, tests and cdk-nag. Actions are pinned to commit SHAs;
`requirements-dev.lock` pins the tested Python graph. The lock is not hash-verified or a complete
cross-platform build lock. pip-audit does not inspect embedded Node bundles, images, all possible
allowed dependency versions, or your deployed SDK/runtime. Build dependencies remain bounded by
packaging configuration rather than vendored artifacts. No scanner proves the absence of secrets.

Configure alarm subscriptions and respond to DLQ/outbox backlog. Test policies and notifications
in a synthetic sandbox before production use. HTTP APIs cannot attach WAF directly; consider a
separately designed CloudFront/WAF front door. Review image digests, egress, secret rotation,
tenant authorization and retained-resource costs for your workload.

CDK also generates a VPC default-security-group custom-resource Lambda. Its provider role uses
AWSLambdaBasicExecutionRole for logs and explicit security-group edit permissions scoped to the
VPC default group. It is separate from toolkit handler roles and appears in the policy inventory.

## Repository and publishing protection

`main` requires a pull request, resolved review conversations, an up-to-date branch and all five
GitHub Actions CI jobs (Python 3.11/3.12/3.13, security scans, build/clean install). Direct pushes,
force pushes and branch deletion are blocked, including for the owner. External review is not
mandatory while the repository has only one maintainer; CI still gates every merge.

Version tags matching `v*` can be created only by the owner and cannot be updated or deleted under
the active tag rules. New GitHub release publication waits for owner approval in the `release`
environment, restricted to version tags. The `pypi` environment also requires owner approval and
accepts workflow runs from `main` only; its workflow separately validates the selected version tag.
Self-approval is permitted so the sole maintainer can complete a release. These settings protect
future workflow runs using this configuration; repository admins can still edit the settings.
Configuring these gates does not publish a new package or configure the PyPI trusted publisher.
