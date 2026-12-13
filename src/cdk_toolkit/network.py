from __future__ import annotations

from collections.abc import Sequence

from aws_cdk import Annotations, RemovalPolicy
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_logs as logs
from constructs import Construct

from ._validation import require_range


class SecureVpc(Construct):
    """VPC with flow logs, a locked-down default security group and free gateway endpoints.

    Cost notes: each NAT gateway and each interface endpoint (per AZ) is billed hourly even when
    idle. ``nat_gateways=0`` creates isolated private subnets; workloads there reach AWS services
    only through VPC endpoints (S3 and DynamoDB gateway endpoints are always added, free of
    charge). Add ``interface_endpoints`` (for example ECR, CloudWatch Logs, Secrets Manager)
    when tasks in isolated subnets must pull images or read secrets.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        max_azs: int = 2,
        nat_gateways: int = 1,
        cidr: str = "10.0.0.0/16",
        flow_log_retention: logs.RetentionDays = logs.RetentionDays.ONE_MONTH,
        interface_endpoints: Sequence[ec2.InterfaceVpcEndpointAwsService] = (),
    ) -> None:
        require_range("max_azs", max_azs, 1, 6)
        require_range("nat_gateways", nat_gateways, 0, max_azs)
        super().__init__(scope, construct_id)
        private_type = (ec2.SubnetType.PRIVATE_WITH_EGRESS if nat_gateways
                        else ec2.SubnetType.PRIVATE_ISOLATED)
        subnets = [ec2.SubnetConfiguration(name="private", subnet_type=private_type,
                                           cidr_mask=20)]
        if nat_gateways:
            subnets.insert(0, ec2.SubnetConfiguration(name="public",
                                                      subnet_type=ec2.SubnetType.PUBLIC,
                                                      cidr_mask=24))
        self.flow_log_group = logs.LogGroup(self, "FlowLogs", retention=flow_log_retention,
                                            removal_policy=RemovalPolicy.DESTROY)
        self.vpc = ec2.Vpc(
            self, "Vpc",
            ip_addresses=ec2.IpAddresses.cidr(cidr),
            max_azs=max_azs,
            nat_gateways=nat_gateways,
            subnet_configuration=subnets,
            restrict_default_security_group=True,
            flow_logs={"All": ec2.FlowLogOptions(
                destination=ec2.FlowLogDestination.to_cloud_watch_logs(self.flow_log_group),
                traffic_type=ec2.FlowLogTrafficType.ALL)},
            gateway_endpoints={
                "S3": ec2.GatewayVpcEndpointOptions(service=ec2.GatewayVpcEndpointAwsService.S3),
                "DynamoDB": ec2.GatewayVpcEndpointOptions(
                    service=ec2.GatewayVpcEndpointAwsService.DYNAMODB),
            },
        )
        self.private_subnets = ec2.SubnetSelection(subnet_type=private_type)
        for index, service in enumerate(interface_endpoints):
            self.vpc.add_interface_endpoint(f"Endpoint{index}", service=service,
                                            private_dns_enabled=True,
                                            subnets=self.private_subnets)
        if nat_gateways == 0 and not interface_endpoints:
            Annotations.of(self).add_info(
                "Private subnets are isolated and only S3/DynamoDB are reachable; add "
                "interface_endpoints for other AWS services.")
