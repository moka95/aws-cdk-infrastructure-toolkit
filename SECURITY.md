# Security policy

## Supported versions

| Version | Supported |
| --- | --- |
| 0.2.x | Yes |
| < 0.2 | No |

## Reporting a vulnerability

Please **do not** open a public issue for security problems. Use GitHub's
[private vulnerability reporting](https://github.com/moka95/aws-cdk-infrastructure-toolkit/security/advisories/new)
for this repository.

Include affected versions, a description, reproduction steps with synthetic data, and impact.
Never include real credentials or customer data.

This is a volunteer-maintained, early-stage project. There is no guaranteed response time; the
goal is to acknowledge reports within 7 days and to coordinate disclosure once a fix is ready.

## Scope

In scope: the constructs, patterns and runtime code in this repository, including insecure
defaults. Out of scope: vulnerabilities in AWS services, the AWS CDK, or third-party
dependencies (report those upstream), and deployments that change the toolkit's defaults.

See [docs/security.md](docs/security.md) for the security model.
