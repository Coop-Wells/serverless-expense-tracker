# Expense Tracking Backend — IT 461 Final Project

A serverless REST API for recording expenses, attaching receipt images, and pulling monthly
spending summaries and month-end CSV exports. Built exactly as described in the approved proposal.

**Services:** API Gateway (REST, API key + usage plan) · Lambda (Python 3.12, 5 functions) ·
DynamoDB (`Expenses` table) · S3 (`expense-receipts-<accountId>`) · EventBridge Scheduler ·
IAM (Learner Lab `LabRole`) · CloudWatch Logs

## Files

| File | What it is |
|---|---|
| `src/expense_handler.py` | **ExpenseHandler** — create, read, update, delete, list/query |
| `src/receipt_url_handler.py` | **ReceiptUrlHandler** — 5-minute pre-signed PUT/GET URLs (receipts and exports) |
| `src/receipt_processor.py` | **ReceiptProcessor** — S3-triggered, links the receipt to its expense |
| `src/summary_handler.py` | **SummaryHandler** — monthly total, per-category totals, count |
| `src/monthly_export.py` | **MonthlyExport** — scheduled CSV export to `exports/<userId>/<yyyy-mm>.csv` |
| `src/common.py` | Shared validation, JSON responses, error handling, DynamoDB query |
| `template.yaml` | CloudFormation template for every resource |
| `deploy.sh` / `teardown.sh` | One-command deploy and clean-up in the Learner Lab |
| `demo.sh` | Walkthrough demo used in the video (curl) |
| `ExpenseTracker.postman_collection.json` | Same walkthrough in Postman |
| `sample-receipt.png` | Receipt image used in the demo |
| `tests/` | Local test harness (moto + API Gateway emulator), 43 edge-case tests |

## Deploy (AWS Academy Learner Lab)

1. Start the lab, open the lab terminal (or AWS CloudShell in the lab account), and upload/unzip this folder.
2. `chmod +x *.sh && ./deploy.sh`
   - Packages `src/`, deploys the `expense-tracker` stack, and writes `API_URL` and `API_KEY` to `.env`.
   - It checks whether `LabRole` trusts `scheduler.amazonaws.com` and `apigateway.amazonaws.com`.
     If the scheduler is not trusted, it falls back to an EventBridge cron rule; if API Gateway is not
     trusted, it deploys without API access logs. Both still log every Lambda run to CloudWatch.
3. `./demo.sh` — steps through every feature, pausing before each one (press Enter).
4. When finished: `./teardown.sh` (empties the bucket and deletes everything).

Postman: import the collection, set `baseUrl` and `apiKey` from `.env`, run requests 00–14 in order.
For request 08, pick `sample-receipt.png` under **Body > binary**.

## API (every route requires the `x-api-key` header)

| Method & path | Lambda | Purpose |
|---|---|---|
| `POST /expenses` | ExpenseHandler | Create (body: userId, amount, category, merchant, expenseDate, note) |
| `GET /expenses?userId&from&to&category` | ExpenseHandler | Query by date range and optional category |
| `GET /expenses/{id}?userId` | ExpenseHandler | Read one |
| `PUT /expenses/{id}` | ExpenseHandler | Update any of amount, category, merchant, expenseDate, note |
| `DELETE /expenses/{id}?userId` | ExpenseHandler | Delete (also deletes its receipt from S3) |
| `POST /expenses/{id}/receipt-url` | ReceiptUrlHandler | Pre-signed PUT URL (body: userId, contentType) |
| `GET /expenses/{id}/receipt?userId` | ReceiptUrlHandler | Pre-signed GET URL for the receipt |
| `GET /summary?userId&month=YYYY-MM` | SummaryHandler | Monthly summary |
| `GET /exports/{month}?userId` | ReceiptUrlHandler | Pre-signed GET URL for the month-end CSV |

`expenseId` is `<expenseDate>#<uuid4>`. In a URL path, send `#` as `%23`.

Categories: food, groceries, transportation, housing, utilities, entertainment, health, shopping,
travel, education, other. Receipt types: image/jpeg, image/png, image/webp, image/heic, application/pdf.

Errors are JSON `{"error": "...", "status": N}`: 400 validation, 404 missing expense/receipt/export,
409 changing the date while a receipt upload is pending, 500 unexpected (logged with stack trace).
A missing or wrong API key gets API Gateway's 403.

## Design notes

- **One Query for any date range.** Partition key `userId`, sort key `expenseId = <date>#<uuid>`.
  `expenseId BETWEEN '<from>' AND '<to>~'` returns the range in date order (`~` sorts after `#`, so
  the end date is included). Summary and export use the same query.
- **Changing an expense's date** changes its sort key, so the update runs as a DynamoDB transaction
  (delete old + put new) and the record is never lost or duplicated.
- **Receipts never pass through Lambda.** The client PUTs straight to S3; the `receipts/` event
  notification invokes ReceiptProcessor, which sets `receiptKey`, `receiptSize`, `receiptContentType`
  and `receiptStatus = "attached"`. If it fails, the record stays `pending` and the client can retry.
- **Bucket is private** (Block Public Access on, SSE-S3 encryption). Access only via 5-minute URLs.
- **Cost:** DynamoDB on-demand, Lambda and API Gateway per request, 14-day log retention, usage plan
  capped at 10 req/s and 5,000 requests/month.

## Test locally (no AWS account needed)

```bash
pip install boto3 "moto[server]" flask
python3 -I tests/local_stack.py &           # fake API on http://127.0.0.1:5056/prod
python3 tests/test_api.py                    # 43 checks
PATH="$PWD/tests/fakebin:$PATH" API_URL=http://127.0.0.1:5056/prod API_KEY=local-test-key ./demo.sh --no-pause
```

## References

- AWS Lambda Developer Guide — https://docs.aws.amazon.com/lambda/latest/dg/
- Amazon DynamoDB Developer Guide — https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/
- Amazon S3 User Guide (pre-signed URLs, event notifications) — https://docs.aws.amazon.com/AmazonS3/latest/userguide/
- Amazon API Gateway Developer Guide (REST APIs, Lambda proxy, API keys, usage plans) — https://docs.aws.amazon.com/apigateway/latest/developerguide/
- Amazon EventBridge Scheduler User Guide — https://docs.aws.amazon.com/scheduler/latest/UserGuide/
- AWS CloudFormation User Guide — https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/
- Boto3 documentation — https://boto3.amazonaws.com/v1/documentation/api/latest/index.html
- moto (local AWS mocking for tests) — https://docs.getmoto.org/
- AI tool: Claude (Anthropic) helped write the code, CloudFormation template, scripts, tests and
  presentation. All design decisions follow the approved proposal and were reviewed by the author.
