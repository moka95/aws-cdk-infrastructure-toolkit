"""Lambda deployment assets bundled with the toolkit.

The ``toolkit_runtime`` package in this directory is uploaded as Lambda code by the toolkit's
patterns. It depends only on the Python standard library and boto3 (provided by the Lambda
Python runtime), and uses relative imports so it can be imported both inside Lambda (as
``toolkit_runtime``) and from the installed package (as ``cdk_toolkit.runtime``).
"""
