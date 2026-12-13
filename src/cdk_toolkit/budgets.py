from __future__ import annotations

from collections.abc import Sequence

from aws_cdk import aws_budgets as budgets
from aws_cdk import aws_sns as sns
from constructs import Construct

from ._validation import require_emails, require_range


class CostBudget(Construct):
    """Monthly AWS Budgets cost guardrail with actual and forecasted alerts.

    Budgets notify; they do not stop spending. Notifications go to up to 10 email addresses
    and/or an SNS topic (use ``NotificationTopic``, whose policy allows AWS Budgets to publish).
    The first two action-free budgets per account are free; see AWS Budgets pricing.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        monthly_limit_usd: float,
        email_addresses: Sequence[str] = (),
        topic: sns.ITopic | None = None,
        actual_thresholds_percent: Sequence[int] = (50, 80, 100),
        forecast_threshold_percent: int | None = 100,
        budget_name: str | None = None,
    ) -> None:
        require_range("monthly_limit_usd", monthly_limit_usd, 1, 1_000_000)
        require_emails("email_addresses", list(email_addresses))
        if len(email_addresses) > 10:
            raise ValueError("AWS Budgets supports at most 10 email subscribers per notification")
        if not email_addresses and topic is None:
            raise ValueError("provide email_addresses and/or topic, otherwise nobody is notified")
        for value in (*actual_thresholds_percent, *(
                [forecast_threshold_percent] if forecast_threshold_percent is not None else [])):
            require_range("threshold percent", value, 1, 1000)
        super().__init__(scope, construct_id)

        subscribers = [budgets.CfnBudget.SubscriberProperty(subscription_type="EMAIL", address=a)
                       for a in email_addresses]
        if topic is not None:
            subscribers.append(budgets.CfnBudget.SubscriberProperty(
                subscription_type="SNS", address=topic.topic_arn))

        def notification(kind: str, threshold: int):
            return budgets.CfnBudget.NotificationWithSubscribersProperty(
                notification=budgets.CfnBudget.NotificationProperty(
                    notification_type=kind, comparison_operator="GREATER_THAN",
                    threshold=threshold, threshold_type="PERCENTAGE"),
                subscribers=subscribers,
            )

        notifications = [notification("ACTUAL", t) for t in sorted(set(actual_thresholds_percent))]
        if forecast_threshold_percent is not None:
            notifications.append(notification("FORECASTED", forecast_threshold_percent))
        if not notifications:
            raise ValueError("provide at least one actual or forecast notification")
        if len(notifications) > 5:
            raise ValueError("AWS Budgets supports at most 5 notifications per budget")

        self.budget = budgets.CfnBudget(
            self, "Budget",
            budget=budgets.CfnBudget.BudgetDataProperty(
                budget_name=budget_name,
                budget_type="COST",
                time_unit="MONTHLY",
                budget_limit=budgets.CfnBudget.SpendProperty(amount=monthly_limit_usd,
                                                             unit="USD"),
            ),
            notifications_with_subscribers=notifications,
        )
