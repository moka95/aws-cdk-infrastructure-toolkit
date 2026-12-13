# Architecture

The toolkit has three layers:

1. **Constructs** (`cdk_toolkit.*`): small L3 constructs with secure, cost-aware defaults and
   synth-time validation. They expose the underlying CDK resources (`.bucket`, `.table`,
   `.function`, `.queue`, …) so you can grant narrowly scoped permissions.
2. **Patterns** (`cdk_toolkit.patterns`): use-case compositions such as Shopify ingestion and
   restaurant orders.
3. **Runtime** (`cdk_toolkit.runtime`, deployed as `toolkit_runtime`): Lambda code used by the
   patterns. Standard library + boto3 only, so no bundling or Docker is needed at synth time.

```mermaid
flowchart LR
  subgraph package[cdk-infrastructure-toolkit]
    C[Constructs<br/>SecureBucket, ResilientQueue, ...]
    P[Patterns<br/>Shopify, Orders]
    R[Runtime<br/>shopify, idempotency, retry, orders, batch]
    G[Governance<br/>tags, guardrails, cdk-nag]
  end
  P --> C
  P -- Lambda asset --> R
  G -. Aspects / Validations .-> C
```

## Shopify webhook ingestion

```mermaid
sequenceDiagram
  participant S as Shopify
  participant A as HTTP API (throttled, access logs)
  participant L as Receiver Lambda
  participant SM as Secrets Manager
  participant D as DynamoDB (idempotency)
  participant B as S3 (large payloads)
  participant E as EventBridge bus (+archive)
  S->>A: POST /webhooks/shopify (raw JSON + HMAC header)
  A->>L: proxy event
  L->>SM: get signing secret(s) (cached 5 min)
  L->>L: constant-time HMAC check over raw bytes
  alt invalid signature / headers / shop
    L-->>S: 401 / 400 / 403 (nothing published)
  end
  L->>D: conditional claim on shop#topic#webhook-id
  alt already completed
    L-->>S: 200 duplicate
  else in progress elsewhere
    L-->>S: 409 (Shopify retries later)
  end
  opt payload > 200 KiB
    L->>B: put payload (claim check)
  end
  L->>E: PutEvents shopify.<topic> (FailedEntryCount checked, retried)
  L->>D: mark completed
  L-->>S: 200 accepted
  E->>E: rules -> consumers (retries + DLQ + alarm)
```

Failure handling: if publishing fails, the claim is released and a 500 is returned so Shopify
retries the delivery. Delivery to EventBridge consumers is at-least-once; consumers must be
idempotent (they can use `IdempotencyStore` keyed on `detail.webhook_id`).

## Restaurant order pipeline

```mermaid
flowchart LR
  POS[POS / kiosk / web<br/>SigV4-signed] -->|POST /orders| API[HTTP API<br/>IAM auth]
  API --> AF[Order API Lambda<br/>validate]
  AF -->|202| POS
  AF --> Q[(SQS intake)]
  Q -->|batch, partial failures| PF[Processor Lambda]
  Q -. after 5 receives .-> DLQ[(DLQ + alarm)]
  PF -->|conditional put| T[(DynamoDB orders)]
  PF -->|order.received / order.rejected| EB{{EventBridge bus}}
  EB -->|rule| K[SNS kitchen topic]
  AF -->|status change<br/>optimistic concurrency| T
  AF -->|order.status_changed| EB
```

Order status state machine:

```mermaid
stateDiagram-v2
  [*] --> RECEIVED
  RECEIVED --> ACCEPTED
  RECEIVED --> REJECTED
  RECEIVED --> CANCELLED
  ACCEPTED --> PREPARING
  ACCEPTED --> CANCELLED
  PREPARING --> READY
  PREPARING --> CANCELLED
  READY --> COMPLETED
  COMPLETED --> [*]
  CANCELLED --> [*]
  REJECTED --> [*]
```

### Exactly-once persistence, at-least-once events

The processor writes the order with `attribute_not_exists(pk)` and an `event_published=false`
flag, publishes `order.received`, then sets the flag. On redelivery:

- same content, flag true → no-op;
- same content, flag false (crashed after the write) → publish again, then set the flag;
- different content under the same order ID → permanent failure, `order.rejected` event.

Validation errors are permanent: they produce `order.rejected` and are acknowledged instead of
cycling until the DLQ. Throttling and timeouts are transient: only those messages are returned
in `batchItemFailures`.

## Fargate worker

```mermaid
flowchart LR
  Q[(ResilientQueue)] -->|backlog metric| AS[Step scaling 0..N]
  AS --> SVC[Fargate service<br/>private subnets, no public IP]
  SVC -->|consume| Q
  SM[Secrets Manager] -->|injected by ECS| SVC
  SVC --> CW[CloudWatch Logs<br/>retention set]
  subgraph VPC[SecureVpc]
    SVC
    NAT[NAT gateway<br/>optional, hourly cost]
    GW[S3 + DynamoDB<br/>gateway endpoints, free]
  end
```

## Design decisions

| Decision | Rationale |
| --- | --- |
| HTTP API instead of REST API | Lower cost, and access logs do not need the account-wide API Gateway CloudWatch role. Trade-off: no request validators, usage plans or WAF association (see roadmap). |
| IAM auth by default | Secure default for service-to-service calls. Unauthenticated routes need an explicit written reason. |
| Customer-managed KMS key on notification topics | CloudWatch, EventBridge and Budgets cannot publish to topics encrypted with the AWS-managed SNS key. |
| ARM64 Lambda, on-demand DynamoDB, SQS-managed SSE | Cost-aware defaults without giving up encryption. |
| Data retained by default | `RemovalPolicy.RETAIN` and deletion protection for tables and buckets. Demo examples opt into `DESTROY` explicitly. |
| Runtime without third-party deps | Patterns synthesize with no Docker or bundling; the code is small enough to read and test. |
| No personal data in the order model | Only an opaque `customer_reference`; reduces privacy and compliance scope. |
