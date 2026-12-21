#!/usr/bin/env bash
# Removes everything deploy.sh created, to protect the Learner Lab budget.
set -euo pipefail

REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-us-east-1}}"
STACK="${STACK_NAME:-expense-tracker}"
export AWS_DEFAULT_REGION="$REGION"

ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
BUCKET="expense-receipts-${ACCOUNT}"
ARTIFACTS="expense-tracker-artifacts-${ACCOUNT}-${REGION}"

echo "Emptying s3://${BUCKET} (CloudFormation cannot delete a non-empty bucket)"
aws s3 rm "s3://${BUCKET}" --recursive 2>/dev/null || true

echo "Deleting stack ${STACK}"
aws cloudformation delete-stack --stack-name "$STACK"
aws cloudformation wait stack-delete-complete --stack-name "$STACK"

echo "Deleting artifacts bucket ${ARTIFACTS}"
aws s3 rb "s3://${ARTIFACTS}" --force 2>/dev/null || true
echo "Done."
