from __future__ import annotations

from aws_cdk import Duration, RemovalPolicy
from aws_cdk import aws_kms as kms
from aws_cdk import aws_s3 as s3
from constructs import Construct

from ._validation import require_range


class SecureBucket(Construct):
    """Private, encrypted, TLS-only, versioned S3 bucket with cost-aware lifecycle rules.

    * Block Public Access on all four settings, ACLs disabled (bucket owner enforced).
    * SSE-S3 by default, or SSE-KMS with a bucket key when ``encryption_key`` is given.
    * Denies non-TLS requests and requires TLS 1.2+.
    * Noncurrent versions expire after ``noncurrent_version_expiration_days`` so versioning
      does not grow storage costs forever; incomplete multipart uploads are aborted.
    * Retained on stack deletion by default.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        removal_policy: RemovalPolicy = RemovalPolicy.RETAIN,
        encryption_key: kms.IKey | None = None,
        noncurrent_version_expiration_days: int = 90,
        expiration_days: int | None = None,
        server_access_logs_bucket: s3.IBucket | None = None,
        server_access_logs_prefix: str | None = None,
        event_bridge_enabled: bool = False,
    ) -> None:
        require_range("noncurrent_version_expiration_days", noncurrent_version_expiration_days,
                      1, 36500)
        if expiration_days is not None:
            require_range("expiration_days", expiration_days, 1, 36500)
        super().__init__(scope, construct_id)
        self.bucket = s3.Bucket(
            self,
            "Bucket",
            encryption=(s3.BucketEncryption.KMS if encryption_key
                        else s3.BucketEncryption.S3_MANAGED),
            encryption_key=encryption_key,
            bucket_key_enabled=True if encryption_key else None,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
            enforce_ssl=True,
            minimum_tls_version=1.2,
            versioned=True,
            removal_policy=removal_policy,
            server_access_logs_bucket=server_access_logs_bucket,
            server_access_logs_prefix=server_access_logs_prefix,
            event_bridge_enabled=event_bridge_enabled,
            lifecycle_rules=[
                s3.LifecycleRule(
                    id="ExpireNoncurrentVersions",
                    noncurrent_version_expiration=Duration.days(noncurrent_version_expiration_days),
                    abort_incomplete_multipart_upload_after=Duration.days(7),
                    expiration=Duration.days(expiration_days) if expiration_days else None,
                ),
            ],
        )
