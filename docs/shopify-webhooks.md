# Shopify webhooks guide

`ShopifyWebhookIngestion` verifies HMAC over raw body bytes and publishes to EventBridge.
The public route is `POST /webhooks/shopify`; API Gateway authentication is deliberately disabled
because Shopify cannot sign SigV4. Configure the app client secret in Secrets Manager, not source,
logs or Lambda environment values. Generated secrets are placeholders, not usable Shopify secrets.

```python
ingestion = ShopifyWebhookIngestion(
    stack, "Shopify", allowed_topics=["orders/create", "orders/paid"],
    allowed_shop_domains=["example-store.myshopify.com"], alarm_topic=alerts.topic,
)
```

Outputs: `WebhookUrl`, `SigningSecretArn`. Register subscriptions with Shopify and subscribe
consumers with `ingestion.events.route_to_function(...)`. Secret rotation accepts a plain secret
or JSON `{"current":"<new>","previous":"<old>"}`. Values are cached for up to five minutes.
When using the SDK helpers outside Lambda, install boto3 separately; Lambda provides its own SDK.

## Authentication, duplicate detection and replay

The signature authenticates **only the raw body**. Shop, topic, delivery/event IDs, API version
and triggered-at headers are not cryptographically bound to it. Allowlists validate header claims;
they cannot authenticate those claims. A party that captures a signed body can change those
headers and reuse its signature. A timestamp check on an unsigned header would not fix this.

Default deduplication uses shop/topic/`X-Shopify-Webhook-Id`, retained for seven days. It prevents
ordinary delivery retries, not malicious changed-ID replay. `X-Shopify-Event-Id` is forwarded for
correlation; distinct subscriptions can have distinct delivery IDs for the same event.

`deduplicate_payloads=True` optionally keys deduplication on SHA-256 of the authenticated body,
independent of headers. This resists changed-header replay after the body has been accepted, but
**also suppresses legitimate byte-identical bodies across topics and shops sharing this receiver**.
Enable it only when that tradeoff suits your subscriptions. It does not authenticate first-use
metadata or prevent replay after the TTL. Use separate signing-secret/receiver trust domains and
validate business identity/state against signed payload fields or an authoritative source before
performing sensitive actions. Do not use header allowlists as tenant authorization.

## Payloads and delivery

Source: `toolkit.shopify`; detail type: `shopify.<claimed-topic>`. Detail includes `shop_domain`,
`topic`, `webhook_id`, `event_id`, `api_version`, `triggered_at`, `payload_sha256` and either `payload`
or `payload_s3={"bucket":"...","key":"..."}`. Header-derived fields are claims, as described above.

Raw bodies over 200 KiB, or JSON whose serialized event exceeds the toolkit's conservative
256 KiB entry budget, use S3 claim checks. JSON escaping can expand a smaller UTF-8 body.
The raw body limit is 1 MiB. Payload objects expire after `payload_retention_days` (default 30).
Grant consumers read access explicitly; align object retention with archive/replay and recovery
windows. An archived event can outlive the object it references. Versioned S3 retries can also
create noncurrent versions until lifecycle expiration.

A non-2xx publish failure asks Shopify to retry; there is no durable inbox before EventBridge
acceptance. Shopify retries are finite. SDK/network latency can exceed Shopify's five-second
request deadline; an eight-second Lambda timeout is not proof of timely acknowledgement. This
path has not been load-tested. Build reconciliation with Shopify for missed deliveries.

Publication followed by a crash before idempotency completion can produce duplicates. Consumers
must be idempotent using authenticated business data and appropriate event/resource versions.
`IdempotencyStore.run_once` alone cannot guarantee exactly-once external side effects.

| Situation | HTTP status |
| --- | --- |
| Accepted / duplicate / ignored topic | 200 |
| Bad signature | 401 |
| Shop claim not allowlisted | 403 |
| Malformed metadata / JSON | 400 |
| Body exceeds limit | 413 |
| Delivery lease held by another invocation | 409 |
| Publication failure | 500 |

Alarms need subscriptions. Stage throttling and reserved concurrency limit abuse; HTTP APIs do
not support direct WAF association. A WAF-protected CloudFront design is a separate integration.
Payloads can contain personal data. Restrict EventBridge archives, S3 and consumer access.

Reference: [Shopify verification and delivery requirements](https://shopify.dev/docs/apps/build/webhooks/verify-deliveries).
