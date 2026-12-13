from __future__ import annotations

from aws_cdk import RemovalPolicy
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_kms as kms
from constructs import Construct

from ._validation import require_non_empty


class SecureTable(Construct):
    """On-demand DynamoDB table with encryption, point-in-time recovery and deletion protection.

    Deletion protection is enabled automatically when the table is retained.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        partition_key: str = "id",
        sort_key: str | None = None,
        time_to_live_attribute: str | None = None,
        removal_policy: RemovalPolicy = RemovalPolicy.RETAIN,
        encryption_key: kms.IKey | None = None,
        deletion_protection: bool | None = None,
        stream: dynamodb.StreamViewType | None = None,
    ) -> None:
        require_non_empty("partition_key", partition_key)
        if sort_key is not None:
            require_non_empty("sort_key", sort_key)
            if sort_key == partition_key:
                raise ValueError("sort_key must differ from partition_key")
        super().__init__(scope, construct_id)
        if deletion_protection is None:
            deletion_protection = removal_policy == RemovalPolicy.RETAIN
        self.table = dynamodb.Table(
            self,
            "Table",
            partition_key=dynamodb.Attribute(name=partition_key,
                                             type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name=sort_key, type=dynamodb.AttributeType.STRING)
            if sort_key else None,
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            encryption=dynamodb.TableEncryption.CUSTOMER_MANAGED if encryption_key
            else dynamodb.TableEncryption.AWS_MANAGED,
            encryption_key=encryption_key,
            point_in_time_recovery_specification=dynamodb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=True),
            time_to_live_attribute=time_to_live_attribute,
            deletion_protection=deletion_protection,
            stream=stream,
            removal_policy=removal_policy,
        )


class IdempotencyTable(SecureTable):
    """Table schema expected by ``cdk_toolkit.runtime.idempotency.IdempotencyStore``.

    Partition key ``pk`` and TTL attribute ``expires_at``. Records are short-lived, so the table
    is destroyed with the stack by default; losing it only means a duplicate could be processed.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        removal_policy: RemovalPolicy = RemovalPolicy.DESTROY,
        encryption_key: kms.IKey | None = None,
    ) -> None:
        super().__init__(scope, construct_id, partition_key="pk",
                         time_to_live_attribute="expires_at", removal_policy=removal_policy,
                         encryption_key=encryption_key)
