"""Stack-wide guardrails implemented as CDK Aspects."""

from __future__ import annotations

import re

import jsii
from aws_cdk import (
    Annotations,
    Aspects,
    CfnDeletionPolicy,
    CfnResource,
    IAspect,
    Tags,
    Validations,
)
from constructs import Construct, IConstruct

_TAG_VALUE = re.compile(r"^[\w .:/=+@-]{1,256}$")

STATEFUL_RESOURCE_TYPES = frozenset({
    "AWS::S3::Bucket",
    "AWS::DynamoDB::Table",
    "AWS::DynamoDB::GlobalTable",
    "AWS::RDS::DBInstance",
    "AWS::RDS::DBCluster",
    "AWS::KMS::Key",
    "AWS::SecretsManager::Secret",
    "AWS::EFS::FileSystem",
    "AWS::Cognito::UserPool",
    "AWS::SQS::Queue",
    "AWS::Events::Archive",
    "AWS::Events::EventBus",
})

HOURLY_COST_RESOURCE_TYPES = {
    "AWS::EC2::NatGateway": "NAT gateway",
    "AWS::EC2::VPCEndpoint": "VPC endpoint (interface endpoints are billed per AZ-hour)",
    "AWS::ElasticLoadBalancingV2::LoadBalancer": "load balancer",
    "AWS::RDS::DBInstance": "database instance",
}


def apply_standard_tags(
    scope: Construct,
    *,
    project: str,
    environment: str,
    owner: str,
    cost_center: str | None = None,
) -> None:
    """Tag every taggable resource for cost allocation and ownership."""
    tags = {"Project": project, "Environment": environment, "Owner": owner,
            "ManagedBy": "aws-cdk"}
    if cost_center:
        tags["CostCenter"] = cost_center
    for key, value in tags.items():
        if not _TAG_VALUE.match(value):
            raise ValueError(f"invalid tag value for {key}: {value!r}")
        Tags.of(scope).add(key, value)


@jsii.implements(IAspect)
class ProductionSafetyAspect:
    """Fail synthesis when a stateful resource would be deleted with its stack.

    Apply to production stages only: ``Aspects.of(prod_stage).add(ProductionSafetyAspect())``.
    """

    def visit(self, node: IConstruct) -> None:
        if (
            isinstance(node, CfnResource)
            and node.cfn_resource_type in STATEFUL_RESOURCE_TYPES
            and (node.cfn_options.deletion_policy in (None, CfnDeletionPolicy.DELETE)
                 or node.cfn_options.update_replace_policy in (None, CfnDeletionPolicy.DELETE))
        ):
            Annotations.of(node).add_error(
                f"{node.cfn_resource_type} would be deleted with the stack or on replacement. Use "
                "RemovalPolicy.RETAIN or SNAPSHOT for production data.")


@jsii.implements(IAspect)
class CostAwarenessAspect:
    """Emit synth-time warnings for resources billed per hour even when idle."""

    def visit(self, node: IConstruct) -> None:
        if isinstance(node, CfnResource):
            label = HOURLY_COST_RESOURCE_TYPES.get(node.cfn_resource_type)
            if label:
                Annotations.of(node).add_warning_v2(
                    "cdk-toolkit:hourly-cost", f"{label} is billed hourly even when idle.")


def add_guardrails(scope: Construct, *, production: bool = False) -> None:
    """Add cost warnings, and for production also the stateful-resource deletion check."""
    Aspects.of(scope).add(CostAwarenessAspect())
    if production:
        Aspects.of(scope).add(ProductionSafetyAspect())


def add_cdk_nag(app: Construct) -> None:
    """Run the cdk-nag AWS Solutions rule pack as a CDK validation plugin.

    Requires ``pip install 'cdk-infrastructure-toolkit[nag]'`` (cdk-nag 3.x). Synthesis fails
    if a rule is violated and not acknowledged. Call on the ``App``.
    """
    try:
        from cdk_nag import AwsSolutionsChecks
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        raise ImportError("install the 'nag' extra to use add_cdk_nag") from exc
    Validations.of(app).add_plugins(AwsSolutionsChecks(app))
