#!/usr/bin/env bash
# Deploys the Expense Tracking Backend into an AWS Academy Learner Lab account.
# Run from the Learner Lab terminal (or any shell with the lab's AWS credentials):
#   ./deploy.sh
# Writes the API URL and API key to .env for demo.sh and Postman.
set -euo pipefail

REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-us-east-1}}"
STACK="${STACK_NAME:-expense-tracker}"
export AWS_DEFAULT_REGION="$REGION"
cd "$(dirname "$0")"

ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
ROLE_ARN="arn:aws:iam::${ACCOUNT}:role/LabRole"
ARTIFACTS="expense-tracker-artifacts-${ACCOUNT}-${REGION}"
echo "Account ${ACCOUNT}, region ${REGION}, stack ${STACK}"

# 1. Which services LabRole trusts decides scheduler vs. cron rule, and API access logs.
TRUST=$(aws iam get-role --role-name LabRole --query 'Role.AssumeRolePolicyDocument' --output json 2>/dev/null || echo "")
USE_SCHEDULER=true
ACCESS_LOGS=false
if [[ -n "$TRUST" ]]; then
  grep -q "scheduler.amazonaws.com" <<<"$TRUST" || USE_SCHEDULER=false
  grep -q "apigateway.amazonaws.com" <<<"$TRUST" && ACCESS_LOGS=true
fi

# 2. API Gateway needs an account-level CloudWatch role before it can write access logs.
if [[ "$ACCESS_LOGS" == true ]]; then
  if aws apigateway update-account \
       --patch-operations "op=replace,path=/cloudwatchRoleArn,value=${ROLE_ARN}" >/dev/null 2>&1; then
    echo "API Gateway CloudWatch logging role set to LabRole"
  else
    echo "Could not set the API Gateway CloudWatch role; deploying without API access logs"
    ACCESS_LOGS=false
  fi
fi
echo "EventBridge Scheduler: ${USE_SCHEDULER}   API access logs: ${ACCESS_LOGS}"

# 3. Bucket for the packaged Lambda code.
if ! aws s3api head-bucket --bucket "$ARTIFACTS" 2>/dev/null; then
  aws s3 mb "s3://${ARTIFACTS}" --region "$REGION"
fi

# 4. Package (zips ./src and uploads it) and deploy.
find src -name '__pycache__' -type d -prune -exec rm -rf {} +
aws cloudformation package \
  --template-file template.yaml \
  --s3-bucket "$ARTIFACTS" \
  --output-template-file packaged.yaml >/dev/null

deploy_stack() {
  aws cloudformation deploy \
    --template-file packaged.yaml \
    --stack-name "$STACK" \
    --parameter-overrides \
        UseEventBridgeScheduler="$1" \
        EnableApiAccessLogs="$2" \
    --no-fail-on-empty-changeset
}

if ! deploy_stack "$USE_SCHEDULER" "$ACCESS_LOGS"; then
  echo "Deploy failed. Recent stack errors:"
  aws cloudformation describe-stack-events --stack-name "$STACK" \
    --query "StackEvents[?contains(ResourceStatus,'FAILED')].[LogicalResourceId,ResourceStatusReason]" \
    --output table | head -30 || true
  if [[ "$USE_SCHEDULER" == true || "$ACCESS_LOGS" == true ]]; then
    echo "Retrying with the Learner Lab fallbacks (EventBridge cron rule, no API access logs)..."
    STATUS=$(aws cloudformation describe-stacks --stack-name "$STACK" \
               --query 'Stacks[0].StackStatus' --output text 2>/dev/null || echo NONE)
    if [[ "$STATUS" == "ROLLBACK_COMPLETE" ]]; then
      aws cloudformation delete-stack --stack-name "$STACK"
      aws cloudformation wait stack-delete-complete --stack-name "$STACK"
    fi
    USE_SCHEDULER=false
    ACCESS_LOGS=false
    deploy_stack false false
  else
    exit 1
  fi
fi

# 5. Read the outputs and the API key value.
output() {
  aws cloudformation describe-stacks --stack-name "$STACK" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text
}
API_URL=$(output ApiUrl)
API_KEY_ID=$(output ApiKeyId)
BUCKET=$(output BucketName)
API_KEY=$(aws apigateway get-api-key --api-key "$API_KEY_ID" --include-value --query value --output text)

cat > .env <<EOF
API_URL=${API_URL}
API_KEY=${API_KEY}
BUCKET=${BUCKET}
AWS_DEFAULT_REGION=${REGION}
EOF

echo
echo "Deployed."
echo "  API URL : ${API_URL}"
echo "  API key : ${API_KEY}"
echo "  Bucket  : ${BUCKET}"
echo "Saved to .env. Next: ./demo.sh"
