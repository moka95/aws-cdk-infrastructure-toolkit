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
  L->>D: conditional claim (delivery key, or optional body hash)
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
  PF -->|transaction| T[(DynamoDB orders)]
  PF -->|same transaction| O[(Durable outbox)]
  O --> D[Dispatcher every minute]
  D -->|publish then delete outbox record| EB{{EventBridge bus}}
  PF -->|order.rejected| EB
  EB -->|rule| K[SNS kitchen topic]
  AF -->|status change<br/>optimistic concurrency| T
  AF -->|same transaction: status event| O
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

### Conditional persistence and durable pending events

Creation and status changes write their event into a retained outbox in the same DynamoDB
transaction as the order mutation. A scheduled dispatcher publishes pending records and deletes
successful ones. This removes the dual-write loss window. It permits duplicates and out-of-order
delivery; versioned event details let consumers detect stale updates. No exactly-once external
side effects or unconditional end-to-end delivery guarantee is provided. See the
[order guide](restaurant-orders.md) for finite-retention boundaries and upgrade recovery.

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
| Customer-managed KMS key on notification topics | CloudWatch/Budgets have account-bound grants; EventBridge SNS targets use dedicated roles trusted only by this account and bus. |
| ARM64 Lambda, on-demand DynamoDB, SQS-managed SSE | Cost-aware defaults without giving up encryption. |
| Data retained by default | Tables/buckets/queues/event bus/archives are retained; idempotency records and logs have separately documented deletion defaults. Expiry and TTL still apply. |
| Runtime without third-party deps | Patterns synthesize with no Docker or bundling; the code is small enough to read and test. |
| Minimal order fields | Opaque customer references are encouraged; free text and metadata are not PII detection or redaction. |
