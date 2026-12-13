"""Runtime tests against moto's in-memory AWS mocks. No real AWS calls or credentials."""

import base64
import importlib
import json
import threading

import boto3
import pytest
from cdk_toolkit.runtime.idempotency import ClaimStatus, IdempotencyStore
from moto import mock_aws

from cdk_toolkit.runtime import idempotency, shopify

SECRET = "synthetic-test-secret"
HANDLERS = "cdk_toolkit.lambda_assets.toolkit_runtime.handlers"


def create_table(name, ttl=True):
    ddb = boto3.client("dynamodb")
    ddb.create_table(TableName=name, BillingMode="PAY_PER_REQUEST",
                     AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
                     KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}])
    return ddb


@pytest.fixture
def aws():
    with mock_aws():
        yield


@pytest.fixture
def clock():
    now = [1_700_000_000.0]
    return now


@pytest.fixture
def store(aws, clock):
    ddb = create_table("idempotency")
    return IdempotencyStore("idempotency", client=ddb, lease_seconds=60, ttl_seconds=3600,
                            clock=lambda: clock[0])


# --- IdempotencyStore ----------------------------------------------------------------------

def test_claim_complete_then_duplicate_returns_stored_result(store):
    claim = store.claim("k1")
    assert claim.status is ClaimStatus.NEW
    assert store.claim("k1").status is ClaimStatus.IN_PROGRESS
    store.complete(claim, {"answer": 42})
    duplicate = store.claim("k1")
    assert duplicate.status is ClaimStatus.COMPLETED
    assert duplicate.result == {"answer": 42}


def test_expired_lease_can_be_taken_over_and_old_owner_cannot_complete(store, clock):
    first = store.claim("k1")
    clock[0] += 61
    second = store.claim("k1")
    assert second.status is ClaimStatus.NEW
    with pytest.raises(idempotency.IdempotencyLeaseLostError):
        store.complete(first, "stale")
    store.complete(second, "fresh")
    assert store.claim("k1").result == "fresh"


def test_release_allows_immediate_retry(store):
    claim = store.claim("k1")
    store.release(claim)
    assert store.claim("k1").status is ClaimStatus.NEW


def test_release_does_not_delete_someone_elses_claim(store, clock):
    first = store.claim("k1")
    clock[0] += 61
    second = store.claim("k1")
    store.release(first)  # no-op: token mismatch
    assert store.claim("k1").status is ClaimStatus.IN_PROGRESS
    store.complete(second, None)


def test_expired_completed_record_is_reprocessed(store, clock):
    store.complete(store.claim("k1"), "old")
    clock[0] += 3601
    assert store.claim("k1").status is ClaimStatus.NEW


def test_run_once(store):
    calls = []
    assert store.run_once("k", lambda: calls.append(1) or "r") == ("r", False)
    assert store.run_once("k", lambda: calls.append(1) or "r") == ("r", True)
    assert len(calls) == 1


def test_run_once_releases_on_failure(store):
    def boom():
        raise RuntimeError("fail")

    with pytest.raises(RuntimeError):
        store.run_once("k", boom)
    assert store.run_once("k", lambda: "ok") == ("ok", False)


def test_run_once_raises_when_in_progress(store):
    store.claim("k")
    with pytest.raises(idempotency.IdempotencyInProgressError):
        store.run_once("k", lambda: "never")


class _AtomicClient:
    """moto's in-memory DynamoDB is not atomic across threads; real DynamoDB conditional writes
    are. Serialize calls to emulate that guarantee so the test checks our claim logic."""

    def __init__(self, client):
        self._client = client
        self._lock = threading.Lock()

    def __getattr__(self, name):
        method = getattr(self._client, name)

        def call(**kwargs):
            with self._lock:
                return method(**kwargs)

        return call


def test_concurrent_claims_have_exactly_one_winner(store):
    store._client = _AtomicClient(store.client)
    results = []
    barrier = threading.Barrier(8)

    def worker():
        barrier.wait()
        results.append(store.claim("race").status)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(ClaimStatus.NEW) == 1


def test_store_validates_arguments(store):
    with pytest.raises(ValueError):
        IdempotencyStore("")
    with pytest.raises(ValueError):
        IdempotencyStore("t", lease_seconds=100, ttl_seconds=50)
    with pytest.raises(ValueError):
        store.claim("")
    with pytest.raises(ValueError):
        store.complete(idempotency.Claim(ClaimStatus.COMPLETED, "k"))


# --- Shopify webhook handler ---------------------------------------------------------------

@pytest.fixture
def shopify_env(aws, monkeypatch):
    sm = boto3.client("secretsmanager")
    arn = sm.create_secret(Name="shopify", SecretString=SECRET)["ARN"]
    create_table("idempotency")
    boto3.client("events").create_event_bus(Name="bus")
    boto3.client("s3").create_bucket(Bucket="payloads")
    # Capture published events through an SQS target.
    sqs = boto3.client("sqs")
    queue_url = sqs.create_queue(QueueName="capture")["QueueUrl"]
    queue_arn = sqs.get_queue_attributes(QueueUrl=queue_url, AttributeNames=["QueueArn"])[
        "Attributes"]["QueueArn"]
    events = boto3.client("events")
    events.put_rule(Name="all", EventBusName="bus",
                    EventPattern=json.dumps({"source": ["toolkit.shopify"]}))
    events.put_targets(Rule="all", EventBusName="bus", Targets=[{"Id": "q", "Arn": queue_arn}])
    for key, value in {"SIGNING_SECRET_ARN": arn, "IDEMPOTENCY_TABLE": "idempotency",
                       "EVENT_BUS_NAME": "bus", "PAYLOAD_BUCKET": "payloads",
                       "ALLOWED_TOPICS": "orders/create,orders/paid",
                       "ALLOWED_SHOP_DOMAINS": "example-store.myshopify.com"}.items():
        monkeypatch.setenv(key, value)
    module = importlib.import_module(f"{HANDLERS}.shopify_webhook")
    module._clients.clear()
    module._secrets.invalidate()

    def received():
        messages = sqs.receive_message(QueueUrl=queue_url, MaxNumberOfMessages=10).get(
            "Messages", [])
        return [json.loads(m["Body"]) for m in messages]

    return module, received


def webhook_event(body: bytes, *, secret=SECRET, webhook_id="wh-0001", topic="orders/create",
                  shop="example-store.myshopify.com", base64_encoded=False, method="POST"):
    return {
        "routeKey": "POST /webhooks/shopify",
        "requestContext": {"http": {"method": method}},
        "headers": {
            "x-shopify-hmac-sha256": shopify.compute_hmac(secret, body),
            "x-shopify-topic": topic,
            "x-shopify-shop-domain": shop,
            "x-shopify-webhook-id": webhook_id,
            "content-type": "application/json",
        },
        "body": base64.b64encode(body).decode() if base64_encoded else body.decode(),
        "isBase64Encoded": base64_encoded,
    }


ORDER_BODY = json.dumps({"id": 1001, "email": "buyer@example.com", "total_price": "12.50"}
                        ).encode()


def test_valid_webhook_is_published_once(shopify_env):
    module, received = shopify_env
    response = module.handler(webhook_event(ORDER_BODY))
    assert response["statusCode"] == 200
    assert json.loads(response["body"]) == {"status": "accepted"}
    duplicate = module.handler(webhook_event(ORDER_BODY))
    assert json.loads(duplicate["body"]) == {"status": "duplicate"}
    events = received()
    assert len(events) == 1
    assert events[0]["detail-type"] == "shopify.orders/create"
    assert events[0]["detail"]["payload"]["id"] == 1001
    assert events[0]["detail"]["shop_domain"] == "example-store.myshopify.com"


def test_base64_encoded_body_is_verified_on_raw_bytes(shopify_env):
    module, received = shopify_env
    response = module.handler(webhook_event(ORDER_BODY, base64_encoded=True))
    assert response["statusCode"] == 200
    assert len(received()) == 1


@pytest.mark.parametrize("kwargs,status", [
    ({"secret": "wrong-secret"}, 401),
    ({"shop": "other-store.myshopify.com"}, 403),
    ({"webhook_id": ""}, 400),
    ({"method": "GET"}, 405),
])
def test_rejected_webhooks_publish_nothing(shopify_env, kwargs, status):
    module, received = shopify_env
    assert module.handler(webhook_event(ORDER_BODY, **kwargs))["statusCode"] == status
    assert received() == []


def test_tampered_body_is_rejected(shopify_env):
    module, received = shopify_env
    event = webhook_event(ORDER_BODY)
    event["body"] = event["body"].replace("12.50", "0.01")
    assert module.handler(event)["statusCode"] == 401
    assert received() == []


def test_non_json_body_is_rejected_after_authentication(shopify_env):
    module, _ = shopify_env
    assert module.handler(webhook_event(b"not json"))["statusCode"] == 400


def test_unsubscribed_topic_is_acknowledged_but_ignored(shopify_env):
    module, received = shopify_env
    response = module.handler(webhook_event(ORDER_BODY, topic="customers/create"))
    assert response["statusCode"] == 200
    assert json.loads(response["body"]) == {"status": "ignored"}
    assert received() == []


def test_oversized_body_is_rejected(shopify_env, monkeypatch):
    module, _ = shopify_env
    monkeypatch.setenv("MAX_BODY_BYTES", "10")
    assert module.handler(webhook_event(ORDER_BODY))["statusCode"] == 413


def test_large_payload_uses_claim_check(shopify_env):
    module, received = shopify_env
    body = json.dumps({"id": 1, "line_items": ["x" * 1000] * 250}).encode()
    assert module.handler(webhook_event(body))["statusCode"] == 200
    detail = received()[0]["detail"]
    assert "payload" not in detail
    obj = boto3.client("s3").get_object(Bucket="payloads", Key=detail["payload_s3"]["key"])
    assert obj["Body"].read() == body


def test_secret_rotation_accepts_previous_secret(shopify_env):
    module, _ = shopify_env
    boto3.client("secretsmanager").put_secret_value(
        SecretId="shopify", SecretString=json.dumps({"current": "new", "previous": SECRET}))
    module._secrets.invalidate()
    assert module.handler(webhook_event(ORDER_BODY))["statusCode"] == 200
    assert module.handler(webhook_event(ORDER_BODY, secret="new", webhook_id="wh-2"))[
        "statusCode"] == 200


def test_publish_failure_releases_claim_so_shopify_retry_succeeds(shopify_env, monkeypatch):
    module, received = shopify_env
    def unavailable(fn):
        raise RuntimeError("EventBridge down")

    with monkeypatch.context() as patch:
        patch.setattr(module, "call_with_retry", unavailable)
        assert module.handler(webhook_event(ORDER_BODY))["statusCode"] == 500
    assert module.handler(webhook_event(ORDER_BODY))["statusCode"] == 200
    assert len(received()) == 1


# --- Order API + processor -----------------------------------------------------------------

@pytest.fixture
def order_env(aws, monkeypatch):
    create_table("orders")
    create_table("outbox")
    sqs = boto3.client("sqs")
    intake_url = sqs.create_queue(QueueName="intake")["QueueUrl"]
    capture_url = sqs.create_queue(QueueName="capture")["QueueUrl"]
    capture_arn = sqs.get_queue_attributes(QueueUrl=capture_url, AttributeNames=["QueueArn"])[
        "Attributes"]["QueueArn"]
    events = boto3.client("events")
    events.create_event_bus(Name="bus")
    events.put_rule(Name="all", EventBusName="bus",
                    EventPattern=json.dumps({"source": ["toolkit.orders"]}))
    events.put_targets(Rule="all", EventBusName="bus", Targets=[{"Id": "q", "Arn": capture_arn}])
    monkeypatch.setenv("OUTBOX_TABLE", "outbox")
    monkeypatch.setenv("ORDERS_TABLE", "orders")
    monkeypatch.setenv("EVENT_BUS_NAME", "bus")
    monkeypatch.setenv("ORDER_QUEUE_URL", intake_url)
    api = importlib.import_module(f"{HANDLERS}.order_api")
    processor = importlib.import_module(f"{HANDLERS}.order_processor")
    dispatcher = importlib.import_module(f"{HANDLERS}.order_outbox")
    dispatcher._clients.clear()
    api._clients.clear()
    processor._clients.clear()

    def drain(url):
        messages = sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10).get("Messages", [])
        for m in messages:
            sqs.delete_message(QueueUrl=url, ReceiptHandle=m["ReceiptHandle"])
        return messages

    def published():
        # Explicitly simulate a scheduled outbox tick before collecting delivered events.
        dispatcher.handler({})
        return [json.loads(m["Body"]) for m in drain(capture_url)]

    def intake_batch():
        return {"Records": [{"messageId": m["MessageId"], "body": m["Body"]}
                            for m in drain(intake_url)]}

    return api, processor, intake_batch, published


ORDER = {
    "order_id": "ord-1001", "location_id": "loc-downtown", "channel": "takeaway",
    "currency": "USD", "customer_reference": "cust-42",
    "items": [{"sku": "burger", "name": "Burger", "quantity": 2, "unit_price": 1099}],
}


def api_event(route, body=None, **path):
    return {"routeKey": route, "pathParameters": path or None,
            "body": json.dumps(body) if body is not None else None}


def test_order_end_to_end(order_env):
    api, processor, intake_batch, published = order_env

    created = api.handler(api_event("POST /orders", ORDER))
    assert created["statusCode"] == 202
    assert json.loads(created["body"])["total"] == 2198

    batch = intake_batch()
    assert processor.handler(batch) == {"batchItemFailures": []}
    events = published()
    assert [e["detail-type"] for e in events] == ["order.received"]
    assert events[0]["detail"]["order"]["total"] == 2198

    # Redelivery of the same message is a no-op.
    assert processor.handler(batch) == {"batchItemFailures": []}
    assert published() == []

    route = "GET /locations/{location_id}/orders/{order_id}"
    found = api.handler(api_event(route, location_id="loc-downtown", order_id="ord-1001"))
    assert found["statusCode"] == 200
    assert json.loads(found["body"])["status"] == "RECEIVED"

    status_route = "POST /locations/{location_id}/orders/{order_id}/status"
    ok = api.handler(api_event(status_route, {"status": "ACCEPTED", "expected_status": "RECEIVED"},
                               location_id="loc-downtown", order_id="ord-1001"))
    assert ok["statusCode"] == 200
    changed = published()
    assert changed[0]["detail-type"] == "order.status_changed"
    assert changed[0]["detail"]["previous_status"] == "RECEIVED"

    invalid = api.handler(api_event(status_route, {"status": "COMPLETED"},
                                    location_id="loc-downtown", order_id="ord-1001"))
    assert invalid["statusCode"] == 409
    stale = api.handler(api_event(status_route, {"status": "PREPARING",
                                                 "expected_status": "RECEIVED"},
                                  location_id="loc-downtown", order_id="ord-1001"))
    assert stale["statusCode"] == 409


def test_order_api_validation_and_routing(order_env):
    api, *_ = order_env
    bad = api.handler(api_event("POST /orders", {**ORDER, "currency": "dollars"}))
    assert bad["statusCode"] == 400
    assert "currency" in " ".join(json.loads(bad["body"])["errors"])
    assert api.handler({"routeKey": "POST /orders", "body": "{"})["statusCode"] == 400
    assert api.handler(api_event("DELETE /orders"))["statusCode"] == 404
    route = "GET /locations/{location_id}/orders/{order_id}"
    assert api.handler(api_event(route, location_id="loc", order_id="missing"))[
        "statusCode"] == 404
    assert api.handler(api_event(route, location_id="../x", order_id="y"))["statusCode"] == 400
    status_route = "POST /locations/{location_id}/orders/{order_id}/status"
    assert api.handler(api_event(status_route, {"nope": 1}, location_id="loc",
                                 order_id="x"))["statusCode"] == 400


def test_processor_rejects_invalid_orders_without_retry(order_env):
    _, processor, _, published = order_env
    batch = {"Records": [
        {"messageId": "m1", "body": json.dumps({"order": {**ORDER, "items": []}})},
        {"messageId": "m2", "body": "not json"},
    ]}
    assert processor.handler(batch) == {"batchItemFailures": []}
    assert [e["detail-type"] for e in published()] == ["order.rejected", "order.rejected"]


def test_processor_rejects_conflicting_duplicate(order_env):
    _, processor, _, published = order_env
    first = {"Records": [{"messageId": "m1", "body": json.dumps({"order": ORDER})}]}
    changed = {**ORDER, "items": [{**ORDER["items"][0], "quantity": 3}]}
    second = {"Records": [{"messageId": "m2", "body": json.dumps({"order": changed})}]}
    processor.handler(first)
    published()
    assert processor.handler(second) == {"batchItemFailures": []}
    assert [e["detail-type"] for e in published()] == ["order.rejected"]


def test_outbox_retries_after_publish_failure(order_env, monkeypatch):
    _, processor, _, published = order_env
    dispatcher = importlib.import_module(f"{HANDLERS}.order_outbox")
    batch = {"Records": [{"messageId": "m1", "body": json.dumps({"order": ORDER})}]}
    assert processor.handler(batch) == {"batchItemFailures": []}
    original = dispatcher._client

    class Offline:
        def put_events(self, **kwargs):
            raise ValueError("offline")

    with monkeypatch.context() as patch:
        patch.setattr(dispatcher, "_client", lambda name: Offline() if name == "events"
                      else original(name))
        with pytest.raises(RuntimeError, match="pending"):
            dispatcher.handler({})
    assert boto3.client("dynamodb").scan(TableName="outbox")["Count"] == 1
    # Retrying the source does not create another durable event.
    assert processor.handler(batch) == {"batchItemFailures": []}
    assert [e["detail-type"] for e in published()] == ["order.received"]
    assert boto3.client("dynamodb").scan(TableName="outbox")["Count"] == 0


def test_processor_sets_ttl_when_retention_configured(order_env, monkeypatch):
    _, processor, _, _ = order_env
    monkeypatch.setenv("ORDER_RETENTION_DAYS", "30")
    processor.handler({"Records": [{"messageId": "m1", "body": json.dumps({"order": ORDER})}]})
    item = boto3.client("dynamodb").get_item(TableName="orders",
                                             Key={"pk": {"S": "loc-downtown#ord-1001"}})["Item"]
    assert int(item["expires_at"]["N"]) > int(item["created_at"]["N"])
    assert item["version"]["N"] == "0"
    assert boto3.client("dynamodb").scan(TableName="outbox")["Count"] == 1


def test_optional_payload_dedup_resists_changed_unsigned_headers(shopify_env, monkeypatch):
    module, received = shopify_env
    monkeypatch.setenv("DEDUPLICATE_PAYLOADS", "true")
    assert module.handler(webhook_event(ORDER_BODY))["statusCode"] == 200
    response = module.handler(webhook_event(ORDER_BODY, webhook_id="changed-id",
                                             topic="orders/paid"))
    assert json.loads(response["body"])["status"] == "duplicate"
    assert len(received()) == 1


def test_unicode_payload_that_expands_when_serialized_uses_claim_check(shopify_env):
    module, received = shopify_env
    body = json.dumps({"text": "é" * 50000}, ensure_ascii=False).encode()
    assert len(body) < module.INLINE_PAYLOAD_LIMIT
    assert module.handler(webhook_event(body))["statusCode"] == 200
    detail = received()[0]["detail"]
    assert "payload_s3" in detail


def test_failed_status_event_publish_does_not_lose_notification(order_env, monkeypatch):
    api, processor, _, published = order_env
    processor.handler({"Records": [{"messageId": "m1", "body": json.dumps({"order": ORDER})}]})
    published()
    real = api._client

    class Offline:
        def put_events(self, **kwargs):
            raise ValueError("offline")

    monkeypatch.setattr(api, "_client", lambda name: Offline() if name == "events" else real(name))
    response = api.handler(api_event(
        "POST /locations/{location_id}/orders/{order_id}/status", {"status": "ACCEPTED"},
        location_id="loc-downtown", order_id="ord-1001"))
    # Committing a status change must durably record its event without a network publish.
    assert response["statusCode"] == 200


def outbox_module():
    return importlib.import_module(f"{HANDLERS}.order_outbox")


def test_status_commit_and_event_are_atomic_when_outbox_write_fails(order_env):
    api, processor, _, published = order_env
    processor.handle_record({"body": json.dumps({"order": ORDER})})
    published()
    ddb = boto3.client("dynamodb")
    ddb.delete_table(TableName="outbox")
    response = api.handler(api_event(
        "POST /locations/{location_id}/orders/{order_id}/status", {"status": "ACCEPTED"},
        location_id="loc-downtown", order_id="ord-1001"))
    assert response["statusCode"] == 500
    item = ddb.get_item(TableName="orders", Key={"pk": {"S": "loc-downtown#ord-1001"}})["Item"]
    assert item["status"]["S"] == "RECEIVED"
    assert item["version"]["N"] == "0"


def test_order_insert_and_event_are_atomic_when_outbox_write_fails(order_env):
    _, processor, _, _ = order_env
    ddb = boto3.client("dynamodb")
    ddb.delete_table(TableName="outbox")
    batch = {"Records": [{"messageId": "m", "body": json.dumps({"order": ORDER})}]}
    assert processor.handler(batch) == {"batchItemFailures": [{"itemIdentifier": "m"}]}
    assert ddb.scan(TableName="orders")["Count"] == 0


def test_status_race_has_one_commit_and_no_event_for_loser(order_env, monkeypatch):
    api, processor, _, published = order_env
    processor.handle_record({"body": json.dumps({"order": ORDER})})
    published()
    ddb = boto3.client("dynamodb")
    real = api._client

    class RacingClient:
        def get_item(self, **kwargs):
            return ddb.get_item(**kwargs)

        def transact_write_items(self, **kwargs):
            # Another request commits between our read and conditional transaction.
            ddb.update_item(TableName="orders", Key={"pk": {"S": "loc-downtown#ord-1001"}},
                            UpdateExpression="SET #s = :s",
                            ExpressionAttributeNames={"#s": "status"},
                            ExpressionAttributeValues={":s": {"S": "CANCELLED"}})
            return ddb.transact_write_items(**kwargs)

    monkeypatch.setattr(api, "_client", lambda name: RacingClient() if name == "dynamodb"
                        else real(name))
    response = api.handler(api_event(
        "POST /locations/{location_id}/orders/{order_id}/status", {"status": "ACCEPTED"},
        location_id="loc-downtown", order_id="ord-1001"))
    assert response["statusCode"] == 409
    assert ddb.scan(TableName="outbox")["Count"] == 0


def test_outbox_retry_after_publish_before_delete_keeps_event_identity(order_env, monkeypatch):
    _, processor, _, published = order_env
    processor.handle_record({"body": json.dumps({"order": ORDER})})
    dispatcher = outbox_module()
    ddb = boto3.client("dynamodb")
    real = dispatcher._client

    class CannotDelete:
        def scan(self, **kwargs):
            return ddb.scan(**kwargs)

        def delete_item(self, **kwargs):
            raise ValueError("delete unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(dispatcher, "_client", lambda name: CannotDelete() if name == "dynamodb"
                      else real(name))
        with pytest.raises(RuntimeError, match="pending"):
            dispatcher.handler({})
    assert ddb.scan(TableName="outbox")["Count"] == 1
    delivered = published()
    assert len(delivered) == 2
    assert delivered[0]["detail"]["event_id"] == delivered[1]["detail"]["event_id"]
    assert ddb.scan(TableName="outbox")["Count"] == 0


def test_outbox_pages_through_more_than_one_scan_page(order_env):
    _, processor, _, published = order_env
    for i in range(26):
        processor.handle_record({"body": json.dumps({"order": {**ORDER, "order_id": f"o-{i}"}})})
    assert outbox_module().handler({})["published"] == 26
    assert boto3.client("dynamodb").scan(TableName="outbox")["Count"] == 0
    assert len(published()) == 10  # SQS ReceiveMessage returns at most 10 per call.


def test_outbox_yields_at_deadline_without_deleting_unpublished_data(order_env):
    _, processor, _, published = order_env
    processor.handle_record({"body": json.dumps({"order": ORDER})})

    class NearDeadline:
        def get_remaining_time_in_millis(self):
            return 4000

    assert outbox_module().handler({}, NearDeadline()) == {"published": 0, "pending": True}
    assert boto3.client("dynamodb").scan(TableName="outbox")["Count"] == 1
    assert len(published()) == 1


def test_legacy_pending_received_event_is_recovered_once(order_env):
    _, processor, _, published = order_env
    processor.handle_record({"body": json.dumps({"order": ORDER})})
    published()
    ddb = boto3.client("dynamodb")
    ddb.update_item(TableName="orders", Key={"pk": {"S": "loc-downtown#ord-1001"}},
                    UpdateExpression="SET event_published = :false",
                    ExpressionAttributeValues={":false": {"BOOL": False}})
    record = {"body": json.dumps({"order": ORDER})}
    processor.handle_record(record)
    processor.handle_record(record)
    assert ddb.scan(TableName="outbox")["Count"] == 1
    assert len(published()) == 1


def test_concurrent_order_deliveries_create_one_order_and_one_outbox_event(order_env):
    _, processor, _, _ = order_env
    processor._clients["dynamodb"] = _AtomicClient(boto3.client("dynamodb"))
    barrier = threading.Barrier(4)
    results = []

    def worker():
        barrier.wait()
        results.append(processor.handler({"Records": [
            {"messageId": "same", "body": json.dumps({"order": ORDER})}]}))

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results == [{"batchItemFailures": []}] * 4
    assert boto3.client("dynamodb").scan(TableName="orders")["Count"] == 1
    assert boto3.client("dynamodb").scan(TableName="outbox")["Count"] == 1


def test_default_delivery_dedup_preserves_identical_bodies_with_distinct_ids(shopify_env):
    module, received = shopify_env
    assert module.handler(webhook_event(ORDER_BODY))["statusCode"] == 200
    response = module.handler(webhook_event(ORDER_BODY, webhook_id="second-delivery"))
    assert json.loads(response["body"])["status"] == "accepted"
    assert len(received()) == 2


def test_crash_after_side_effect_demonstrates_run_once_is_not_exactly_once(store, clock):
    effects = []
    claim = store.claim("effect")
    effects.append("done")  # Process dies before it can call complete(claim).
    clock[0] += 61
    assert store.run_once("effect", lambda: effects.append("done")) == (None, False)
    assert len(effects) == 2
    with pytest.raises(idempotency.IdempotencyLeaseLostError):
        store.complete(claim)


def test_deletion_between_duplicate_condition_and_read_retries_intake(order_env, monkeypatch):
    from botocore.exceptions import ClientError

    _, processor, _, _ = order_env

    class DisappearingOrder:
        def transact_write_items(self, **kwargs):
            raise ClientError({"Error": {"Code": "TransactionCanceledException"},
                               "CancellationReasons": [{"Code": "ConditionalCheckFailed"},
                                                       {"Code": "None"}]}, "TransactWriteItems")

        def get_item(self, **kwargs):
            return {}

    monkeypatch.setattr(processor, "_client", lambda name: DisappearingOrder())
    result = processor.handler({"Records": [{"messageId": "race",
                                              "body": json.dumps({"order": ORDER})}]})
    assert result == {"batchItemFailures": [{"itemIdentifier": "race"}]}
