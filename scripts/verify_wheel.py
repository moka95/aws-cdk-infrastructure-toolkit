"""Run with a clean virtualenv's Python -I outside the source checkout."""

import subprocess
import sys
import tempfile
from pathlib import Path

from aws_cdk import App, Stack
from cdk_toolkit.runtime.shopify import compute_hmac, verify_hmac

from cdk_toolkit import RestaurantOrderPipeline, ShopifyWebhookIngestion, __version__

with tempfile.TemporaryDirectory() as directory:
    app = App(outdir=directory)
    stack = Stack(app, "CleanInstall")
    ShopifyWebhookIngestion(stack, "Shopify")
    RestaurantOrderPipeline(stack, "Orders")
    app.synth()
    if not verify_hmac(b"x", compute_hmac("k", b"x"), "k"):
        raise RuntimeError("runtime helper verification failed")
    assets = list(Path(directory).glob("asset.*/toolkit_runtime/handlers/order_outbox.py"))
    if not assets:
        raise RuntimeError("wheel is missing its Lambda runtime assets")
    asset = assets[0].parents[2]
    # No site packages: matches Lambda's top-level asset layout and confirms lazy SDK imports.
    code = (f"import sys; sys.path.insert(0, {str(asset)!r}); "
            "from toolkit_runtime.handlers import order_api, order_processor, order_outbox, "
            "shopify_webhook; assert all(callable(m.handler) for m in "
            "(order_api, order_processor, order_outbox, shopify_webhook))")
    subprocess.run([sys.executable, "-I", "-S", "-c", code], check=True)  # noqa: S603
print("Clean wheel installation, synthesis and Lambda asset imports OK", __version__)
