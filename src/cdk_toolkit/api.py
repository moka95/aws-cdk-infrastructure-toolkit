from __future__ import annotations

import json
from collections.abc import Sequence

import jsii
from aws_cdk import Duration, RemovalPolicy
from aws_cdk import aws_apigateway as apigw_v1
from aws_cdk import aws_apigatewayv2 as apigw
from aws_cdk import aws_apigatewayv2_authorizers as authorizers
from aws_cdk import aws_apigatewayv2_integrations as integrations
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cw_actions
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_sns as sns
from constructs import Construct

from ._nag import acknowledge
from ._validation import require_range
from .compute import MonitoredFunction

_ACCESS_LOG_FORMAT = json.dumps({
    "requestId": "$context.requestId",
    "ip": "$context.identity.sourceIp",
    "requestTime": "$context.requestTime",
    "httpMethod": "$context.httpMethod",
    "routeKey": "$context.routeKey",
    "status": "$context.status",
    "protocol": "$context.protocol",
    "responseLength": "$context.responseLength",
    "integrationLatency": "$context.integrationLatency",
    "integrationError": "$context.integrationErrorMessage",
    "authorizerError": "$context.authorizer.error",
})


@jsii.implements(apigw.IAccessLogSettings)
class _AccessLogSettings:
    def __init__(self, destination: apigw.IAccessLogDestination,
                 fmt: apigw_v1.AccessLogFormat) -> None:
        self._destination = destination
        self._format = fmt

    @property
    def destination(self) -> apigw.IAccessLogDestination:
        return self._destination

    @property
    def format(self) -> apigw_v1.AccessLogFormat:
        return self._format


class SecureHttpApi(Construct):
    """API Gateway HTTP API with IAM authorization by default, throttling and JSON access logs.

    HTTP APIs are cheaper than REST APIs and do not need the account-wide API Gateway
    CloudWatch role for access logging. Routes default to IAM (SigV4) authorization; a route
    must opt out explicitly with ``authorization="none"`` and should then authenticate inside
    the integration (for example, Shopify HMAC verification).
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        api_name: str | None = None,
        throttling_rate_limit: int = 50,
        throttling_burst_limit: int = 100,
        log_retention: logs.RetentionDays = logs.RetentionDays.ONE_MONTH,
        alarm_topic: sns.ITopic | None = None,
        server_error_threshold: int = 5,
    ) -> None:
        require_range("throttling_rate_limit", throttling_rate_limit, 1, 10000)
        require_range("throttling_burst_limit", throttling_burst_limit, 1, 5000)
        super().__init__(scope, construct_id)
        self.api = apigw.HttpApi(self, "Api", api_name=api_name, create_default_stage=False)
        self._integration_count = 0
        self.access_logs = logs.LogGroup(self, "AccessLogs", retention=log_retention,
                                         removal_policy=RemovalPolicy.DESTROY)
        self.stage = apigw.HttpStage(
            self, "DefaultStage",
            http_api=self.api,
            stage_name="$default",
            auto_deploy=True,
            throttle=apigw.ThrottleSettings(rate_limit=throttling_rate_limit,
                                            burst_limit=throttling_burst_limit),
            access_log_settings=_AccessLogSettings(
                apigw.LogGroupLogDestination(self.access_logs),
                apigw_v1.AccessLogFormat.custom(_ACCESS_LOG_FORMAT),
            ),
        )
        self.server_error_alarm = cloudwatch.Alarm(
            self, "ServerErrors",
            alarm_description="API returned 5xx responses",
            metric=self.api.metric_server_error(period=Duration.minutes(5), statistic="sum"),
            threshold=server_error_threshold, evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        self.alarms = [self.server_error_alarm]
        if alarm_topic is not None:
            self.server_error_alarm.add_alarm_action(cw_actions.SnsAction(alarm_topic))

    @property
    def url(self) -> str:
        return self.stage.url

    def add_lambda_route(
        self,
        path: str,
        methods: Sequence[apigw.HttpMethod],
        function: MonitoredFunction | lambda_.IFunction,
        *,
        authorization: str = "iam",
        unauthenticated_reason: str | None = None,
        integration_timeout_seconds: int = 29,
    ) -> list[apigw.HttpRoute]:
        """Add a Lambda proxy route.

        ``authorization="none"`` requires ``unauthenticated_reason`` describing how the
        integration authenticates callers; it is recorded in the validation report.
        """
        if authorization not in {"iam", "none"}:
            raise ValueError('authorization must be "iam" or "none"')
        if authorization == "none" and not (unauthenticated_reason or "").strip():
            raise ValueError("unauthenticated routes require unauthenticated_reason")
        if not path.startswith("/"):
            raise ValueError("path must start with /")
        require_range("integration_timeout_seconds", integration_timeout_seconds, 1, 29)
        fn = function.function if isinstance(function, MonitoredFunction) else function
        self._integration_count += 1
        integration = integrations.HttpLambdaIntegration(
            f"Integration{self._integration_count}", fn,
            payload_format_version=apigw.PayloadFormatVersion.VERSION_2_0,
            timeout=Duration.seconds(integration_timeout_seconds),
        )
        authorizer = authorizers.HttpIamAuthorizer() if authorization == "iam" else \
            apigw.HttpNoneAuthorizer()
        routes = self.api.add_routes(path=path, methods=list(methods), integration=integration,
                                     authorizer=authorizer)
        if authorization == "none":
            for route in routes:
                acknowledge(route, "AwsSolutions-APIG4", str(unauthenticated_reason))
        return routes
