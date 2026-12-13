"""Example worker. Invoke only with non-sensitive demo data, e.g. {"request_id": "demo-1"}.

Idempotent: the DynamoDB write is conditional on the request ID, and the S3 key is derived from
it, so retries use the same logical keys. A versioned bucket may retain repeated object versions.
"""

import json
import os
import re

_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def handler(event, context):
    import boto3
    from botocore.exceptions import ClientError

    request_id = str((event or {}).get("request_id", ""))
    if not _ID.fullmatch(request_id):
        raise ValueError("request_id must match ^[A-Za-z0-9_-]{1,64}$")
    try:
        boto3.client("dynamodb").put_item(
            TableName=os.environ["TABLE_NAME"],
            Item={"id": {"S": request_id}, "status": {"S": "received"}},
            ConditionExpression="attribute_not_exists(id)",
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
    boto3.client("s3").put_object(
        Bucket=os.environ["BUCKET_NAME"], Key=f"events/{request_id}.json",
        Body=json.dumps({"id": request_id}), ContentType="application/json")
    return {"id": request_id}
