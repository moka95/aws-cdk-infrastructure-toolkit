"""Runtime helpers shared by the toolkit's Lambda handlers.

Modules:

* ``shopify`` - Shopify webhook HMAC verification and header parsing.
* ``idempotency`` - DynamoDB-backed idempotency with leases and TTL.
* ``retry`` - exponential backoff with full jitter.
* ``orders`` - generic restaurant order validation and status transitions.
* ``batch`` - SQS partial batch failure processing.
* ``http`` - API Gateway proxy event helpers.
* ``secrets`` - cached Secrets Manager reads.
* ``events`` - EventBridge publishing that checks for partial failures.
"""

__version__ = "0.2.0"
