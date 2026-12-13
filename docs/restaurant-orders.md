# Restaurant orders guide

`RestaurantOrderPipeline` is a vendor-neutral order intake starting point. All routes use IAM
(SigV4). Grant clients `execute-api:Invoke` only on the locations/routes they should access;
the runtime does not implement tenant membership or role-based business authorization.
Prices are supplied by the caller; this is not a trusted product catalog or payment system.

| Method & path | Body | Result |
| --- | --- | --- |
| `POST /orders` | Order JSON | `202` + totals; accepted by SQS, not yet persisted |
| `GET /locations/{location_id}/orders/{order_id}` | – | `200` order, status, version, or `404` |
| `POST /locations/{location_id}/orders/{order_id}/status` | `{"status":"ACCEPTED","expected_status":"RECEIVED"}` | `200` committed status and pending event; `409` for invalid/concurrent transitions |

```json
{
  "order_id": "ord-1001", "location_id": "loc-downtown", "channel": "takeaway",
  "currency": "USD", "customer_reference": "cust-42", "tip": 150, "notes": "No onions",
  "items": [{"sku":"burger-classic","name":"Classic Burger","quantity":2,"unit_price":1099,
             "modifiers":[{"name":"Extra cheese","price":100}]}]
}
```

Amounts are integer minor units; channels are `dine_in`, `takeaway`, `delivery`, `online`.
There may be 1–100 items, quantities 1–99. Unknown root, item and modifier fields are rejected.
The normalized JSON representation must fit within 60 KiB, including JSON escaping.
Currency validation checks three uppercase letters; it does not validate the ISO currency registry.

Use opaque references. Free-text names, notes and metadata **can contain personal data**; the
library does not detect or redact it. The same applies to identifiers that happen to be names
or phone numbers. Restrict storage, logs, archives and subscriber access accordingly.

## Persistence and events

A new order and `order.received` outbox record are written in one DynamoDB transaction.
A status update and `order.status_changed` outbox record use another transaction, conditioned
on the previous status. Matching duplicates do not replace the order or create another event;
conflicting content emits `order.rejected`. A `202` does not resolve duplicate conflicts.

The retained `.outbox` table has **no TTL**. `.outbox_dispatcher` scans it every minute, publishes
each record, then deletes only that published record. Publication failures leave records for a
later scheduled invocation. This adds approximately one minute of normal notification latency,
plus processing time; there is no latency SLA. Transactions and scans add DynamoDB cost.

Events use source `toolkit.orders`. `order.received` and `order.status_changed` include a stable
`detail.event_id` and an order `version` (initially 0). Deduplicate by event ID. Delivery can be
duplicated, delayed or reordered: for example, a dispatcher can publish and crash before deletion,
or two scheduled invocations can scan the same record. Consumers should compare versions or
read current order state; kitchen subscribers must tolerate duplicates. `order.rejected` is
published directly before acknowledging an invalid/conflicting SQS message and can also repeat.

SQS retries and DLQs have finite retention. Operators must resolve alarms and redrive before
expiration. `order_retention_days=0` keeps orders indefinitely; positive values enable asynchronous
DynamoDB TTL deletion. Once an order is deleted, the same ID can be accepted again. Pending outbox
events survive order TTL deletion and may describe an order that is no longer queryable.

## Operations and upgrade from 0.2.0

- Subscribe `alarm_topic`: API 5xx, Lambda errors/throttles, intake DLQ/age and event failure DLQ.
- Watch outbox item count/backlog and dispatcher duration; scans are a simple small-workload
  implementation. Sustained load or persistent failures can exceed one invocation's capacity.
- A full outbox scan can contain sensitive order data. Limit operator permissions and consider
  a sharded/indexed dispatcher before high-volume use. No throughput/load test has been performed.
- Existing v0.2.0 orders with `event_published=false` are moved atomically to the outbox when their
  intake message is redelivered. Operators must find and redrive any older unpublished records
  whose SQS message is no longer available. Status events already lost by v0.2.0 cannot be recovered
  automatically; reconstruct them from your own authoritative history if one exists.
- Deploy the updated pattern and runtime together. Standalone handlers now require `OUTBOX_TABLE`
  and the corresponding transaction grants. No migration or AWS deployment was performed here.
- Queues, event bus/archive, orders and outbox are retained by default. Retention on stack deletion
  does not prevent configured message/archive expiry. Retained resources still incur costs.

Limitations: no location/status query, no payment handling, no guaranteed event order, no business
catalog validation, and no tenant authorization beyond the IAM permissions you configure.
