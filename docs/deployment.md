# Optional sandbox deployment

**Deploying creates billable AWS resources.** The maintainer has not deployed these examples as
part of the 0.2.x release validation; only synthesis, unit tests and cdk-nag checks are
automated. Use an isolated sandbox account with a budget, never production.

Cost notes for the examples:
- `fargate_worker` creates a NAT gateway (billed hourly even when idle) and Container Insights.
- `NotificationTopic` creates a KMS customer-managed key (monthly charge per key).
- Lambda, API Gateway, SQS, SNS, EventBridge and DynamoDB on-demand are pay-per-use.

## Steps

1. Configure an AWS CLI profile for the sandbox account and check the identity:

   ```sh
   export AWS_PROFILE=sandbox
   aws sts get-caller-identity
   ```

2. Bootstrap once per account and region (replace placeholders):

   ```sh
   npx aws-cdk@2 bootstrap aws://ACCOUNT_ID/REGION
   ```

3. Review, then deploy:

   ```sh
   npx aws-cdk@2 diff   --app "python examples/restaurant_orders/app.py"
   npx aws-cdk@2 deploy --app "python examples/restaurant_orders/app.py"
   ```

4. Confirm the SNS email subscription sent to the address you configured (replace
   `ops@example.com` with your own address in a local copy of the example first).

5. Test with synthetic data only. For the order API, use a SigV4-signing client such as
   `awscurl`.

## Clean up

```sh
npx aws-cdk@2 destroy --app "python examples/restaurant_orders/app.py"
```

Retained resources (tables, buckets, secrets, KMS keys) are **not** deleted by `destroy`. Find
them by the stack's tags, then empty and delete them manually if they only hold demo data.
KMS keys can only be scheduled for deletion (7–30 days). Do not delete a shared CDK bootstrap
stack without checking its other users.

## GitHub Actions deployments (optional)

Deploy `GitHubOidcDeployRole` once from your workstation, then use the role ARN in a workflow:

```yaml
permissions:
  id-token: write
  contents: read
steps:
  - uses: aws-actions/configure-aws-credentials@v4
    with:
      role-to-assume: arn:aws:iam::ACCOUNT_ID:role/ROLE_NAME
      aws-region: REGION
  - run: npx aws-cdk@2 deploy --require-approval broadening --app "python app.py"
```

For 0.2.1, order events use an additional retained outbox table and a scheduled Lambda. Review
transaction/scan costs and [upgrade recovery](restaurant-orders.md) before replacing existing handlers.
