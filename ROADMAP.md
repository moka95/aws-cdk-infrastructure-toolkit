# Roadmap

Priorities are driven by real user issues. Items are planned, not promised.

## Next (0.3)
- Sandbox deployment validation of all examples, with documented results.
- Kitchen display query: GSI on location and status, plus `GET /locations/{id}/orders?status=`.
- CloudFront + WAF front-door design for public HTTP APIs (no direct WAF association).
- Custom domain and TLS certificate support for HTTP APIs.
- CloudWatch dashboard construct summarising pattern alarms.

## Later
- Load-balanced Fargate service (ALB, HTTPS only, access logs).
- Shopify GraphQL Admin API client helper with rate-limit-aware retries.
- Step Functions pattern for multi-step order fulfilment.
- Multi-account deployment guide (CDK Pipelines or GitHub environments).
- Publishing to PyPI via trusted publishing after the first external feedback.

## Non-goals
- Replacing general construct libraries or Powertools for AWS Lambda.
- Vendor-specific POS integrations in the core package.
