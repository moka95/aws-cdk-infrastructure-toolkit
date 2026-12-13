from __future__ import annotations

import re
from collections.abc import Sequence

from aws_cdk import Duration, Stack
from aws_cdk import aws_iam as iam
from constructs import Construct

from ._nag import acknowledge

GITHUB_OIDC_URL = "https://token.actions.githubusercontent.com"
_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_REF_PART = re.compile(r"^[A-Za-z0-9_./-]+$")


class GitHubOidcDeployRole(Construct):
    """IAM role that GitHub Actions can assume with OIDC to run ``cdk deploy``. No stored keys.

    The trust policy is restricted to one repository and to explicit branches and/or GitHub
    environments (no wildcards). The role may only assume the CDK bootstrap roles
    (``cdk-<qualifier>-*``), so its effective permissions are those of the bootstrap
    deploy role, and CloudFormation performs the deployment.

    Pass ``oidc_provider_arn`` if the account already has the GitHub OIDC provider; an account
    can contain only one provider per URL.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        repository: str,
        branches: Sequence[str] = ("main",),
        environments: Sequence[str] = (),
        oidc_provider_arn: str | None = None,
        cdk_qualifier: str = "hnb659fds",
        max_session_hours: int = 1,
    ) -> None:
        if not _REPO.fullmatch(repository):
            raise ValueError("repository must look like 'owner/name' without wildcards")
        if not branches and not environments:
            raise ValueError("specify at least one branch or environment")
        for value in (*branches, *environments):
            if not _REF_PART.fullmatch(value) or "*" in value:
                raise ValueError(f"invalid branch or environment name: {value!r}")
        if not re.fullmatch(r"[a-z0-9]{1,10}", cdk_qualifier):
            raise ValueError("cdk_qualifier must be 1-10 lowercase alphanumeric characters")
        if not 1 <= max_session_hours <= 12:
            raise ValueError("max_session_hours must be between 1 and 12")
        super().__init__(scope, construct_id)

        if oidc_provider_arn:
            self.provider_arn = oidc_provider_arn
        else:
            provider = iam.OidcProviderNative(
                self, "GitHubProvider", url=GITHUB_OIDC_URL, client_ids=["sts.amazonaws.com"])
            self.provider_arn = provider.oidc_provider_arn

        subjects = [f"repo:{repository}:ref:refs/heads/{b}" for b in branches]
        subjects += [f"repo:{repository}:environment:{e}" for e in environments]
        self.role = iam.Role(
            self, "Role",
            description=f"GitHub Actions deploy role for {repository}",
            max_session_duration=Duration.hours(max_session_hours),
            assumed_by=iam.FederatedPrincipal(
                self.provider_arn,
                conditions={
                    "StringEquals": {
                        "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
                    },
                    "ForAnyValue:StringEquals": {
                        "token.actions.githubusercontent.com:sub": subjects,
                    },
                },
                assume_role_action="sts:AssumeRoleWithWebIdentity",
            ),
        )
        stack = Stack.of(self)
        self.role.add_to_policy(iam.PolicyStatement(
            sid="AssumeCdkBootstrapRoles",
            actions=["sts:AssumeRole", "sts:TagSession"],
            resources=[f"arn:{stack.partition}:iam::{stack.account}:role/"
                       f"cdk-{cdk_qualifier}-{kind}-role-{stack.account}-*"
                       for kind in ("deploy", "file-publishing", "image-publishing", "lookup")],
        ))
        acknowledge(self.role, "AwsSolutions-IAM5",
                    "May only assume the CDK bootstrap roles for this qualifier "
                    "(cdk-<qualifier>-*); their names include a region-specific suffix.")
        self.subjects = subjects
