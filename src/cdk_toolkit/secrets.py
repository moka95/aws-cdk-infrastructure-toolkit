from __future__ import annotations

from aws_cdk import RemovalPolicy
from aws_cdk import aws_kms as kms
from aws_cdk import aws_secretsmanager as secretsmanager
from constructs import Construct

from ._nag import acknowledge


class ManagedSecret(Construct):
    """Secrets Manager secret whose value never appears in templates or source code.

    By default a random placeholder is generated. For third-party credentials (such as a Shopify
    app client secret), set the real value after deployment::

        aws secretsmanager put-secret-value --secret-id <arn> --secret-string file://secret.txt

    Grant access with ``secret.grant_read(function)``; pass the ARN, never the value, to code.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        description: str,
        encryption_key: kms.IKey | None = None,
        removal_policy: RemovalPolicy = RemovalPolicy.RETAIN,
        password_length: int = 48,
    ) -> None:
        if not 16 <= password_length <= 4096:
            raise ValueError("password_length must be between 16 and 4096")
        super().__init__(scope, construct_id)
        self.secret = secretsmanager.Secret(
            self, "Secret",
            description=description,
            encryption_key=encryption_key,
            removal_policy=removal_policy,
            generate_secret_string=secretsmanager.SecretStringGenerator(
                password_length=password_length, exclude_punctuation=True),
        )

        acknowledge(self.secret, "AwsSolutions-SMG4",
                    "Intended for third-party credentials (e.g. Shopify app secrets) that are "
                    "issued and rotated by the provider, not by a Secrets Manager rotation "
                    "Lambda. Rotate them in the provider and update the value.")

    def grant_read(self, grantee):
        return self.secret.grant_read(grantee)
