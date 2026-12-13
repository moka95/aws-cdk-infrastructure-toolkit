"""Documented cdk-nag acknowledgements for intentional, reviewed design decisions.

These use core ``aws_cdk.Validations`` and do not require cdk-nag to be installed. Every
acknowledgement is narrow (a specific construct and rule) and carries a reason that appears in
the validation report. See docs/security.md for the full list.
"""

from __future__ import annotations

from aws_cdk import Acknowledgment, Validations
from constructs import IConstruct


def acknowledge(scope: IConstruct, rule_id: str, reason: str) -> None:
    Validations.of(scope).acknowledge(Acknowledgment(id=rule_id, reason=reason))
