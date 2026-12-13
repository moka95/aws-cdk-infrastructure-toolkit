"""Security-conscious, cost-aware AWS CDK constructs and patterns for Python."""

from .api import SecureHttpApi
from .budgets import CostBudget
from .compute import MonitoredFunction
from .containers import FargateWorkerService
from .database import IdempotencyTable, SecureTable
from .events import EventBusWithArchive
from .governance import (
    CostAwarenessAspect,
    ProductionSafetyAspect,
    add_cdk_nag,
    add_guardrails,
    apply_standard_tags,
)
from .iam import GitHubOidcDeployRole
from .messaging import NotificationTopic, ResilientQueue
from .network import SecureVpc
from .patterns import RestaurantOrderPipeline, ShopifyWebhookIngestion
from .secrets import ManagedSecret
from .storage import SecureBucket

__version__ = "0.2.1"

__all__ = [
    "CostAwarenessAspect",
    "CostBudget",
    "EventBusWithArchive",
    "FargateWorkerService",
    "GitHubOidcDeployRole",
    "IdempotencyTable",
    "ManagedSecret",
    "MonitoredFunction",
    "NotificationTopic",
    "ProductionSafetyAspect",
    "ResilientQueue",
    "RestaurantOrderPipeline",
    "SecureBucket",
    "SecureHttpApi",
    "SecureTable",
    "SecureVpc",
    "ShopifyWebhookIngestion",
    "__version__",
    "add_cdk_nag",
    "add_guardrails",
    "apply_standard_tags",
]
