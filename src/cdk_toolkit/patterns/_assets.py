from __future__ import annotations

from pathlib import Path

from aws_cdk import aws_lambda as lambda_

ASSET_DIR = Path(__file__).resolve().parent.parent / "lambda_assets"


def runtime_code() -> lambda_.Code:
    """Lambda code for ``toolkit_runtime`` (stdlib + boto3 only; no bundling or Docker)."""
    return lambda_.Code.from_asset(
        str(ASSET_DIR), exclude=["__pycache__", "*.pyc"])
