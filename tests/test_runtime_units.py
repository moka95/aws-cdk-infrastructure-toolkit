"""Unit tests for the pure-Python runtime helpers (no AWS calls)."""

import base64
import json

import pytest

from cdk_toolkit.runtime import batch, events, http, orders, retry, secrets, shopify

SECRET = "synthetic-test-secret"
BODY = b'{"id":1001,"total_price":"12.50"}'


def headers(**overrides):
    base = {
        "X-Shopify-Hmac-Sha256": shopify.compute_hmac(SECRET, BODY),
        "X-Shopify-Topic": "orders/create",
        "X-Shopify-Shop-Domain": "example-store.myshopify.com",
        "X-Shopify-Webhook-Id": "b54557e4-bdd9-4b37-8a5f-bf7d70bcd043",
        "X-Shopify-Api-Version": "2026-10",
    }
    base.update(overrides)
    return base


# --- Shopify -------------------------------------------------------------------------------

def test_hmac_known_vector():
    import hashlib
    import hmac as std_hmac

    expected = base64.b64encode(std_hmac.new(b"key", b"body", hashlib.sha256).digest()).decode()
    assert shopify.compute_hmac("key", b"body") == expected


def test_verify_hmac_accepts_valid_signature():
    assert shopify.verify_hmac(BODY, shopify.compute_hmac(SECRET, BODY), SECRET)


@pytest.mark.parametrize("signature", [None, "", "not-base64", shopify.compute_hmac("other", BODY)])
def test_verify_hmac_rejects_invalid_signature(signature):
    assert not shopify.verify_hmac(BODY, signature, SECRET)


def test_verify_hmac_rejects_tampered_body():
    assert not shopify.verify_hmac(BODY + b" ", shopify.compute_hmac(SECRET, BODY), SECRET)


def test_verify_hmac_supports_rotation_and_rejects_empty_secrets():
    sig = shopify.compute_hmac("previous", BODY)
    assert shopify.verify_hmac(BODY, sig, ["current", "previous"])
    assert not shopify.verify_hmac(BODY, sig, [])
    assert not shopify.verify_hmac(BODY, sig, ["", ""])
    assert not shopify.verify_hmac("text-not-bytes", sig, ["previous"])


def test_parse_signing_secrets():
    assert shopify.parse_signing_secrets(" abc \n") == ["abc"]
    assert shopify.parse_signing_secrets('{"current": "a", "previous": "b"}') == ["a", "b"]
    assert shopify.parse_signing_secrets('{"current": "a"}') == ["a"]
    assert shopify.parse_signing_secrets("") == []


def test_parse_metadata_is_case_insensitive():
    meta = shopify.parse_metadata({k.lower(): v for k, v in headers().items()})
    assert meta.topic == "orders/create"
    assert meta.shop_domain == "example-store.myshopify.com"
    assert meta.idempotency_key.startswith("shopify#example-store.myshopify.com#orders/create#")


@pytest.mark.parametrize("override", [
    {"X-Shopify-Topic": ""},
    {"X-Shopify-Topic": "orders"},
    {"X-Shopify-Shop-Domain": "evil.example.com"},
    {"X-Shopify-Webhook-Id": ""},
    {"X-Shopify-Webhook-Id": "a/b"},
    {"X-Shopify-Event-Id": "../x"},
])
def test_parse_metadata_rejects_bad_headers(override):
    with pytest.raises(shopify.WebhookHeaderError):
        shopify.parse_metadata(headers(**override))


def test_topic_allowlist():
    assert shopify.topic_allowed("orders/create", [])
    assert shopify.topic_allowed("orders/create", ["orders/create", " "])
    assert not shopify.topic_allowed("customers/create", ["orders/create"])


# --- HTTP helpers --------------------------------------------------------------------------

def test_raw_body_decodes_base64():
    encoded = base64.b64encode(b"\x00\x01binary").decode()
    assert http.raw_body({"body": encoded, "isBase64Encoded": True}) == b"\x00\x01binary"
    assert http.raw_body({"body": "plain"}) == b"plain"
    assert http.raw_body({}) == b""
    with pytest.raises(http.BadRequestError):
        http.raw_body({"body": "***", "isBase64Encoded": True})


def test_json_body_limits_and_errors():
    assert http.json_body({"body": '{"a": 1}'}) == {"a": 1}
    with pytest.raises(http.BadRequestError):
        http.json_body({"body": "{"})
    with pytest.raises(http.BadRequestError):
        http.json_body({"body": "x" * 20}, max_bytes=10)


def test_route_key_for_both_payload_formats():
    assert http.route_key({"routeKey": "POST /orders"}) == "POST /orders"
    assert http.route_key({"httpMethod": "get", "resource": "/x"}) == "GET /x"
    assert http.method({"requestContext": {"http": {"method": "post"}}}) == "POST"


def test_json_response_has_security_headers():
    response = http.json_response(200, {"ok": True})
    assert response["headers"]["x-content-type-options"] == "nosniff"
    assert response["headers"]["cache-control"] == "no-store"
    assert json.loads(response["body"]) == {"ok": True}


# --- Retry ---------------------------------------------------------------------------------

class FakeClientError(Exception):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.response = {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}}


def test_transient_error_classification():
    assert retry.is_transient_error(FakeClientError("ThrottlingException"))
    assert retry.is_transient_error(FakeClientError("Whatever", status=503))
    assert retry.is_transient_error(TimeoutError())
    assert not retry.is_transient_error(FakeClientError("ValidationException"))
    assert not retry.is_transient_error(ValueError("bad"))


def test_backoff_delays_are_capped_and_jittered():
    delays = list(retry.backoff_delays(6, base_delay=1, max_delay=4, rng=lambda: 1.0))
    assert delays == [1, 2, 4, 4, 4]
    assert list(retry.backoff_delays(3, rng=lambda: 0.0)) == [0.0, 0.0]
    with pytest.raises(ValueError):
        list(retry.backoff_delays(0))


def test_call_with_retry_retries_transient_errors_then_succeeds():
    calls, sleeps = [], []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise FakeClientError("ThrottlingException")
        return "ok"

    assert retry.call_with_retry(flaky, attempts=3, sleep=sleeps.append, rng=lambda: 0.5) == "ok"
    assert len(calls) == 3 and len(sleeps) == 2


def test_call_with_retry_gives_up_and_reraises():
    def always():
        raise FakeClientError("ThrottlingException")

    with pytest.raises(FakeClientError):
        retry.call_with_retry(always, attempts=2, sleep=lambda _: None)


def test_call_with_retry_does_not_retry_permanent_errors():
    calls = []

    def bad():
        calls.append(1)
        raise ValueError("permanent")

    with pytest.raises(ValueError):
        retry.call_with_retry(bad, attempts=5, sleep=lambda _: None)
    assert len(calls) == 1


def test_retrying_decorator():
    attempts = []

    @retry.retrying(attempts=2, sleep=lambda _: None)
    def work(x):
        attempts.append(x)
        if len(attempts) == 1:
            raise TimeoutError()
        return x * 2

    assert work(21) == 42


# --- Orders --------------------------------------------------------------------------------

def valid_order(**overrides):
    order = {
        "order_id": "ord-1001", "location_id": "loc-downtown", "channel": "takeaway",
        "currency": "USD", "tip": 150,
        "items": [
            {"sku": "burger-classic", "name": "Classic Burger", "quantity": 2, "unit_price": 1099,
             "modifiers": [{"name": "Extra cheese", "price": 100}]},
            {"sku": "fries", "name": "Fries", "quantity": 1, "unit_price": 399},
        ],
    }
    order.update(overrides)
    return order


def test_validate_order_computes_totals_in_minor_units():
    order = orders.validate_order(valid_order())
    assert order.subtotal == 2 * (1099 + 100) + 399
    assert order.total == order.subtotal + 150
    assert order.key == "loc-downtown#ord-1001"
    assert order.to_dict()["channel"] == "takeaway"


def test_fingerprint_is_stable_and_content_sensitive():
    a = orders.validate_order(valid_order())
    b = orders.validate_order(valid_order())
    c = orders.validate_order(valid_order(tip=0))
    assert a.fingerprint() == b.fingerprint() != c.fingerprint()


@pytest.mark.parametrize("overrides,fragment", [
    ({"order_id": "bad id!"}, "order_id"),
    ({"location_id": ""}, "location_id"),
    ({"channel": "drone"}, "channel"),
    ({"currency": "usd"}, "currency"),
    ({"items": []}, "items"),
    ({"items": [{"sku": "x", "name": "X", "quantity": 0, "unit_price": 1}]}, "quantity"),
    ({"items": [{"sku": "x", "name": "X", "quantity": 1, "unit_price": 1.5}]}, "unit_price"),
    ({"items": [{"sku": "x", "name": "X", "quantity": True, "unit_price": 1}]}, "quantity"),
    ({"items": ["x"]}, "must be an object"),
    ({"tip": -1}, "tip"),
    ({"customer_reference": "Jane Doe"}, "customer_reference"),
    ({"metadata": {"k": 1}}, "metadata"),
    ({"email": "a@example.com"}, "unknown fields"),
])
def test_validate_order_rejects_bad_input(overrides, fragment):
    with pytest.raises(orders.OrderValidationError) as info:
        orders.validate_order(valid_order(**overrides))
    assert any(fragment in e for e in info.value.errors)


def test_validate_order_requires_object():
    with pytest.raises(orders.OrderValidationError):
        orders.validate_order(["not", "an", "object"])


def test_validate_order_collects_all_errors():
    with pytest.raises(orders.OrderValidationError) as info:
        orders.validate_order({"order_id": "", "items": "x"})
    assert len(info.value.errors) >= 4


def test_status_transitions():
    assert orders.check_transition("RECEIVED", "ACCEPTED") is orders.OrderStatus.ACCEPTED
    assert orders.check_transition("PREPARING", "READY") is orders.OrderStatus.READY
    for current, target in [("RECEIVED", "READY"), ("COMPLETED", "CANCELLED"),
                            ("READY", "PREPARING"), ("RECEIVED", "UNKNOWN")]:
        with pytest.raises(orders.InvalidTransitionError):
            orders.check_transition(current, target)


def test_terminal_states_have_no_transitions():
    for status in (orders.OrderStatus.COMPLETED, orders.OrderStatus.CANCELLED,
                   orders.OrderStatus.REJECTED):
        assert orders.ALLOWED_TRANSITIONS[status] == frozenset()


# --- Batch ---------------------------------------------------------------------------------

def test_batch_reports_only_transient_failures():
    permanent_seen = []

    def handle(record):
        if record["body"] == "transient":
            raise RuntimeError("boom")
        if record["body"] == "permanent":
            raise batch.PermanentError("invalid")

    event = {"Records": [{"messageId": m, "body": m} for m in ("ok", "transient", "permanent")]}
    result = batch.process_sqs_batch(event, handle,
                                     on_permanent_failure=lambda r, e: permanent_seen.append(r))
    assert result == {"batchItemFailures": [{"itemIdentifier": "transient"}]}
    assert [r["messageId"] for r in permanent_seen] == ["permanent"]


def test_batch_retries_when_permanent_failure_handler_fails():
    def handle(record):
        raise batch.PermanentError("invalid")

    def failing_handler(record, exc):
        raise RuntimeError("cannot publish")

    result = batch.process_sqs_batch({"Records": [{"messageId": "m1", "body": "{}"}]}, handle,
                                     on_permanent_failure=failing_handler)
    assert result["batchItemFailures"] == [{"itemIdentifier": "m1"}]


def test_record_json():
    assert batch.record_json({"body": '{"a": 1}'}) == {"a": 1}
    with pytest.raises(batch.PermanentError):
        batch.record_json({"body": "not json"})


# --- Events --------------------------------------------------------------------------------

class FakeEvents:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def put_events(self, Entries):
        self.calls.append(Entries)
        return self.response


def test_event_publisher_raises_on_partial_failure():
    client = FakeEvents({"FailedEntryCount": 1, "Entries": [
        {"ErrorCode": "ThrottlingException", "ErrorMessage": "slow down"}]})
    publisher = events.EventPublisher("bus", "test.source", client=client)
    with pytest.raises(events.EventPublishError) as info:
        publisher.publish("thing.happened", {"a": 1})
    assert retry.is_transient_error(info.value)


def test_event_publisher_returns_event_id_and_rejects_oversized_entries():
    client = FakeEvents({"FailedEntryCount": 0, "Entries": [{"EventId": "e-1"}]})
    publisher = events.EventPublisher("bus", "test.source", client=client)
    assert publisher.publish("thing.happened", {"a": 1}) == "e-1"
    assert client.calls[0][0]["Source"] == "test.source"
    with pytest.raises(ValueError, match="256 KiB"):
        publisher.build_entry("big", {"blob": "x" * 300_000})
    with pytest.raises(ValueError):
        events.EventPublisher("", "src")


# --- Secrets -------------------------------------------------------------------------------

class FakeSecrets:
    def __init__(self):
        self.calls = 0

    def get_secret_value(self, SecretId):
        self.calls += 1
        return {"SecretString": f"value-{self.calls}"}


def test_secret_cache_ttl_and_invalidate():
    now = [0.0]
    client = FakeSecrets()
    cache = secrets.SecretCache(client=client, ttl_seconds=60, clock=lambda: now[0])
    assert cache.get("arn") == "value-1"
    assert cache.get("arn") == "value-1"
    now[0] = 61
    assert cache.get("arn") == "value-2"
    cache.invalidate("arn")
    assert cache.get("arn") == "value-3"
    cache.invalidate()
    assert client.calls == 3


@pytest.mark.parametrize("field,value", [("order_id", "ord\n"), ("currency", "USD\n")])
def test_identifiers_reject_trailing_newlines(field, value):
    with pytest.raises(orders.OrderValidationError):
        orders.validate_order(valid_order(**{field: value}))


def test_unknown_nested_order_fields_are_rejected():
    payload = valid_order()
    payload["items"][0]["email"] = "buyer@example.com"
    with pytest.raises(orders.OrderValidationError):
        orders.validate_order(payload)


def test_hmac_rejects_non_ascii_in_signature():
    signature = shopify.compute_hmac(SECRET, BODY)
    assert not shopify.verify_hmac(BODY, signature + "é", SECRET)


@pytest.mark.parametrize("explicit", [True, False])
def test_fifo_batch_stops_after_first_retryable_failure(explicit):
    seen = []

    def handle(record):
        seen.append(record["messageId"])
        if record["messageId"] == "bad":
            raise TimeoutError()

    records = [{"messageId": name, "eventSourceARN": "arn:aws:sqs:us-east-1:123:orders.fifo"}
               for name in ("ok", "bad", "later")]
    if explicit:
        for record in records:
            record.pop("eventSourceARN")
    result = batch.process_sqs_batch({"Records": records}, handle, fifo=explicit)
    assert seen == ["ok", "bad"]
    assert result["batchItemFailures"] == [{"itemIdentifier": "bad"}, {"itemIdentifier": "later"}]


def test_order_serialization_budget_prevents_dynamodb_and_event_overflows():
    payload = valid_order()
    payload["items"] = [{"sku": f"item-{i}", "name": "é" * 100, "quantity": 1, "unit_price": 1}
                        for i in range(100)]
    # Raw UTF-8 is small, but ensure_ascii serialization expands every non-ASCII character.
    assert len(json.dumps(payload, ensure_ascii=False).encode()) < 64 * 1024
    with pytest.raises(orders.OrderValidationError, match="60 KiB"):
        orders.validate_order(payload)


def test_unknown_modifier_fields_are_rejected():
    payload = valid_order()
    payload["items"][0]["modifiers"][0]["phone"] = "555-0100"
    with pytest.raises(orders.OrderValidationError, match="unknown fields"):
        orders.validate_order(payload)


@pytest.mark.parametrize("header,value", [("X-Shopify-Topic", "orders/create\n"),
                                          ("X-Shopify-Event-Id", "id\n")])
def test_shopify_metadata_uses_full_string_validation(header, value):
    # Whitespace around headers is intentionally normalized; internal newlines must fail.
    with pytest.raises(shopify.WebhookHeaderError):
        shopify.parse_metadata(headers(**{header: value + "x"}))


def test_transaction_conflicts_are_distinguished_from_operational_failures():
    from cdk_toolkit.lambda_assets.toolkit_runtime import outbox

    error = FakeClientError("TransactionCanceledException")
    assert not outbox.conditional_failure(error)
    error.response["CancellationReasons"] = [{"Code": "ConditionalCheckFailed"}, {"Code": "None"}]
    assert outbox.conditional_failure(error)
    error.response["CancellationReasons"][1] = {"Code": "ProvisionedThroughputExceeded"}
    assert not outbox.conditional_failure(error)
    assert not outbox.conditional_failure(ValueError())
