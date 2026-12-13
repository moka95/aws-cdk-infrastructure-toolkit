# Restaurant orders guide

`RestaurantOrderPipeline` is a vendor-neutral order intake for restaurants: a POS, a kiosk or an
online shop sends orders, and the kitchen is notified. It is a starting point, not a POS.

## API

All routes use IAM (SigV4) authorization. Give your client an IAM role with
`execute-api:Invoke` on the API, and sign requests with an AWS SDK or `awscurl`.

| Method & path | Body | Result |
| --- | --- | --- |
| `POST /orders` | Order JSON (below) | `202` + computed totals; queued for processing |
| `GET /locations/{location_id}/orders/{order_id}` | – | `200` order + status, or `404` |
| `POST /locations/{location_id}/orders/{order_id}/status` | `{"status": "ACCEPTED", "expected_status": "RECEIVED"}` | `200`, or `409` on invalid or concurrent transitions |

### Order payload (synthetic example)

```json
{
  "order_id": "ord-1001",
  "location_id": "loc-downtown",
  "channel": "takeaway",
  "currency": "USD",
  "customer_reference": "cust-42",
  "tip": 150,
  "notes": "No onions",
  "items": [
    {"sku": "burger-classic", "name": "Classic Burger", "quantity": 2, "unit_price": 1099,
     "modifiers": [{"name": "Extra cheese", "price": 100}]}
  ]
}
```

Rules: amounts are integers in minor units (cents); `channel` is `dine_in`, `takeaway`,
`delivery` or `online`; up to 100 line items with quantities 1–99. Unknown fields are rejected.
`customer_reference` must be an opaque ID; names, phone numbers or emails are rejected by design.

`order_id` is chosen by the client and acts as the idempotency key per location. Sending the
same order twice is safe. Sending different content under an existing ID produces
`order.rejected`.

## Events (source `toolkit.orders`)

| detail-type | When |
| --- | --- |
| `order.received` | Order persisted for the first time (the kitchen topic is notified) |
| `order.rejected` | Invalid or conflicting order reached the processor |
| `order.status_changed` | Status transition succeeded |

## Operations

- Alarms: API 5xx, Lambda errors and throttles, DLQ not empty, queue age, EventBridge target
  failures. Pass `alarm_topic` to get notified.
- Messages that fail 5 times with transient errors land in the DLQ. After fixing the cause,
  redrive them from the SQS console (DLQ redrive); processing is idempotent.
- `order_retention_days` sets a DynamoDB TTL (0 keeps orders forever). The table is retained
  and deletion-protected by default.

## Known limitations

- No query by location and status yet (a GSI for kitchen displays is on the roadmap).
- No payment handling; integrate your payment provider separately.
- Kitchen notifications go to SNS (email or SMS subscriptions, or your own consumer).
