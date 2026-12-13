# Shopify webhooks guide

`ShopifyWebhookIngestion` gives you an HTTPS endpoint for Shopify webhooks that authenticates
each request, de-duplicates retries and publishes events to EventBridge.

## Deploy (sandbox)

```python
ingestion = ShopifyWebhookIngestion(
    stack, "Shopify",
    allowed_topics=["orders/create", "orders/paid", "app/uninstalled"],
    allowed_shop_domains=["your-dev-store.myshopify.com"],
    alarm_topic=alerts.topic,
)
```

Outputs: `WebhookUrl` and `SigningSecretArn`.

1. Store your Shopify app's **client secret** in the secret (never commit it):

   ```sh
   aws secretsmanager put-secret-value --secret-id "$SIGNING_SECRET_ARN" \
     --secret-string file://client-secret.txt && rm client-secret.txt
   ```

   For rotation, store JSON with both values for the changeover period:
   `{"current": "<new>", "previous": "<old>"}`. The Lambda caches the value for up to 5 minutes.

2. Register `WebhookUrl` for each topic (via the Shopify admin API, the app configuration file,
   or the Partner Dashboard).

3. Subscribe consumers:

   ```python
   ingestion.events.route_to_function(
       "PaidOrders", ShopifyWebhookIngestion.pattern_for_topic("orders/paid"), my_function)
   ```

## Event format

```json
{
  "source": "toolkit.shopify",
  "detail-type": "shopify.orders/create",
  "detail": {
    "shop_domain": "example-store.myshopify.com",
    "topic": "orders/create",
    "webhook_id": "b54557e4-...",
    "event_id": "...",
    "api_version": "2026-10",
    "triggered_at": "...",
    "payload_sha256": "...",
    "payload": { "...": "original Shopify JSON" }
  }
}
```

Payloads over 200 KiB are not inlined. `detail.payload_s3 = {"bucket", "key"}` points to the
stored body instead, and those objects expire after `payload_retention_days` (30).

## Responses

| Situation | Status | Shopify behaviour |
| --- | --- | --- |
| Accepted / duplicate / unsubscribed topic | 200 | Done |
| Bad signature | 401 | Retries, then may remove the subscription |
| Shop not in allowlist | 403 | Retries |
| Malformed headers or body | 400 | Retries |
| Same webhook currently being processed | 409 | Retries later |
| Publishing failed | 500 | Retries |

Shopify expects a fast response; the Lambda only verifies, stores small state and publishes.
Do slow work in consumers.

## Security notes

- Verification uses the raw request bytes (base64-decoded when API Gateway marks the body as
  binary). Parsing and re-serializing JSON before verification would break signatures.
- Comparison is constant-time, and every configured secret is checked.
- The route is unauthenticated at API Gateway because Shopify cannot sign SigV4 requests. The
  API has stage throttling, and the function has reserved concurrency (20) to cap the cost of
  floods of unsigned requests. Consider AWS WAF for public production endpoints (roadmap).
- Shopify webhooks can contain customer personal data. Restrict who can read the EventBridge
  archive, the S3 bucket and the logs; the handler does not log payloads.
- Delivery to consumers is at-least-once. Make consumers idempotent.

Reference: [Shopify: validate webhook origin](https://shopify.dev/docs/apps/build/webhooks/subscribe/https).
