"""Import the Lambda runtime helpers from the installed package.

Example::

    from cdk_toolkit.runtime import shopify
    from cdk_toolkit.runtime.idempotency import IdempotencyStore

The same code is deployed to Lambda as the top-level ``toolkit_runtime`` package.
"""

import sys as _sys

from .lambda_assets.toolkit_runtime import (
    batch,
    events,
    http,
    idempotency,
    orders,
    retry,
    secrets,
    shopify,
)

__all__ = ["batch", "events", "http", "idempotency", "orders", "retry", "secrets", "shopify"]

# Allow ``import cdk_toolkit.runtime.<module>`` in addition to attribute access.
for _name in __all__:
    _sys.modules[f"{__name__}.{_name}"] = globals()[_name]
