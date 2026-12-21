#!/usr/bin/env bash
# Walkthrough demo for the video. Exercises every feature through API Gateway with curl.
#   ./demo.sh             pauses before each step (press Enter to continue)
#   ./demo.sh --no-pause  runs straight through
# Reads API_URL and API_KEY from .env (written by deploy.sh).
set -euo pipefail
cd "$(dirname "$0")"
[[ -f .env ]] && set -a && source .env && set +a
: "${API_URL:?Run ./deploy.sh first (API_URL missing)}"
: "${API_KEY:?Run ./deploy.sh first (API_KEY missing)}"
USER_ID="${USER_ID:-cooper}"
MONTH="${MONTH:-2026-10}"
PAUSE=true
[[ "${1:-}" == "--no-pause" ]] && PAUSE=false

BOLD=$'\e[1m'; CYAN=$'\e[36m'; GREEN=$'\e[32m'; DIM=$'\e[2m'; RESET=$'\e[0m'
step() {
  echo; echo "${BOLD}${CYAN}=== $* ===${RESET}"
  if $PAUSE; then read -r -p "${DIM}[Enter]${RESET} " _; fi
}
pretty() { python3 -c 'import json,sys
raw=sys.stdin.read()
try: print(json.dumps(json.loads(raw), indent=2))
except Exception: print(raw)'; }
field() { python3 -c 'import json,sys
d=json.load(sys.stdin)
for k in sys.argv[1].split("."): d=d[int(k)] if isinstance(d,list) else d[k]
print(d)' "$1" < /tmp/last.json; }
enc() { python3 -c 'import sys,urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$1"; }

# api METHOD PATH [JSON]  -> prints the call and the response; body saved to /tmp/last.json
api() {
  local method=$1 path=$2 data=${3:-}
  echo "${GREEN}\$ curl -X ${method} \$API_URL${path}${RESET}${data:+  ${DIM}${data}${RESET}}"
  local args=(-s -o /tmp/last.json -w '%{http_code}' -X "$method" "${API_URL}${path}" -H "x-api-key: ${API_KEY}")
  [[ -n "$data" ]] && args+=(-H "Content-Type: application/json" -d "$data")
  local code; code=$(curl "${args[@]}")
  echo "HTTP ${code}"; pretty < /tmp/last.json
}
quiet() {  # same call, no output (used for setup)
  local method=$1 path=$2 data=${3:-}
  local args=(-s -o /tmp/last.json -w '%{http_code}' -X "$method" "${API_URL}${path}" -H "x-api-key: ${API_KEY}")
  [[ -n "$data" ]] && args+=(-H "Content-Type: application/json" -d "$data")
  curl "${args[@]}" >/dev/null
}

# Start from a clean slate for this user so the numbers are the same every run.
quiet GET "/expenses?userId=${USER_ID}"
for id in $(python3 -c 'import json; [print(e["expenseId"]) for e in json.load(open("/tmp/last.json")).get("expenses",[])]'); do
  quiet DELETE "/expenses/$(enc "$id")?userId=${USER_ID}"
done

step "0. API key + usage plan: a request without x-api-key is rejected by API Gateway"
echo "${GREEN}\$ curl \$API_URL/expenses?userId=${USER_ID}   (no x-api-key header)${RESET}"
curl -s -w '\nHTTP %{http_code}\n' "${API_URL}/expenses?userId=${USER_ID}"

step "1. Create expenses  (POST /expenses -> ExpenseHandler -> DynamoDB PutItem)"
api POST /expenses "{\"userId\":\"${USER_ID}\",\"amount\":64.82,\"category\":\"groceries\",\"merchant\":\"Trader Joe's\",\"expenseDate\":\"2026-10-03\",\"note\":\"Weekly groceries\"}"
GROCERIES_ID=$(field expenseId)
echo "${DIM}Creating five more October expenses, then one in November:${RESET}"
quiet POST /expenses "{\"userId\":\"${USER_ID}\",\"amount\":45.10,\"category\":\"transportation\",\"merchant\":\"Shell\",\"expenseDate\":\"2026-10-07\",\"note\":\"Gas\"}"
quiet POST /expenses "{\"userId\":\"${USER_ID}\",\"amount\":13.45,\"category\":\"food\",\"merchant\":\"Chipotle\",\"expenseDate\":\"2026-10-12\",\"note\":\"Lunch\"}"
LUNCH_ID=$(field expenseId)
quiet POST /expenses "{\"userId\":\"${USER_ID}\",\"amount\":28.00,\"category\":\"entertainment\",\"merchant\":\"AMC Theatres\",\"expenseDate\":\"2026-10-18\",\"note\":\"Movie night\"}"
MOVIE_ID=$(field expenseId)
quiet POST /expenses "{\"userId\":\"${USER_ID}\",\"amount\":15.20,\"category\":\"food\",\"merchant\":\"Cava\",\"expenseDate\":\"2026-10-24\",\"note\":\"Dinner\"}"
DINNER_ID=$(field expenseId)
quiet POST /expenses "{\"userId\":\"${USER_ID}\",\"amount\":112.37,\"category\":\"utilities\",\"merchant\":\"Dominion Energy\",\"expenseDate\":\"2026-10-29\",\"note\":\"Electric bill\"}"
api POST /expenses "{\"userId\":\"${USER_ID}\",\"amount\":6.75,\"category\":\"food\",\"merchant\":\"Starbucks\",\"expenseDate\":\"2026-11-02\",\"note\":\"Coffee (November - outside the October range)\"}"

step "2. Validation  (400 for a negative amount, a bad category, a bad date)"
api POST /expenses "{\"userId\":\"${USER_ID}\",\"amount\":-5,\"category\":\"food\",\"merchant\":\"Test\",\"expenseDate\":\"2026-10-01\"}"
api POST /expenses "{\"userId\":\"${USER_ID}\",\"amount\":5,\"category\":\"yachts\",\"merchant\":\"Test\",\"expenseDate\":\"2026-10-01\"}"
api POST /expenses "{\"userId\":\"${USER_ID}\",\"amount\":5,\"category\":\"food\",\"merchant\":\"Test\",\"expenseDate\":\"2026-02-30\"}"

step "3. Read one expense  (GET /expenses/{id}) and a missing one (404)"
api GET "/expenses/$(enc "$LUNCH_ID")?userId=${USER_ID}"
api GET "/expenses/$(enc "2026-10-01#00000000-0000-0000-0000-000000000000")?userId=${USER_ID}"

step "4. Query by date range  (one DynamoDB Query: expenseId BETWEEN 2026-10-01 AND 2026-10-31~)"
api GET "/expenses?userId=${USER_ID}&from=2026-10-01&to=2026-10-31"
echo "${BOLD}count = $(field count)  (the November coffee is excluded)${RESET}"

step "5. Query by date range + category  (?category=food)"
api GET "/expenses?userId=${USER_ID}&from=2026-10-01&to=2026-10-31&category=food"

step "6. Update an expense  (PUT /expenses/{id} -> UpdateItem)"
api PUT "/expenses/$(enc "$LUNCH_ID")" "{\"userId\":\"${USER_ID}\",\"amount\":14.95,\"note\":\"Lunch + drink\"}"
echo "${DIM}Changing the date moves the sort key (delete + put in one transaction):${RESET}"
api PUT "/expenses/$(enc "$DINNER_ID")" "{\"userId\":\"${USER_ID}\",\"expenseDate\":\"2026-10-25\"}"

step "7a. Receipt: ask for a pre-signed upload URL  (POST /expenses/{id}/receipt-url)"
api POST "/expenses/$(enc "$GROCERIES_ID")/receipt-url" "{\"userId\":\"${USER_ID}\",\"contentType\":\"image/png\"}"
UPLOAD_URL=$(field uploadUrl)

step "7b. Upload the image straight to S3 with HTTP PUT (bypasses Lambda + API Gateway)"
echo "${GREEN}\$ curl -X PUT -H 'Content-Type: image/png' --upload-file sample-receipt.png '<pre-signed URL>'${RESET}"
curl -s -o /dev/null -w 'S3 responded HTTP %{http_code}\n' -X PUT -H "Content-Type: image/png" \
  --upload-file sample-receipt.png "$UPLOAD_URL"

step "7c. S3 ObjectCreated event -> ReceiptProcessor -> record now says receiptStatus = attached"
for _ in $(seq 1 15); do
  quiet GET "/expenses/$(enc "$GROCERIES_ID")?userId=${USER_ID}"
  [[ "$(field receiptStatus)" == "attached" ]] && break
  sleep 1
done
api GET "/expenses/$(enc "$GROCERIES_ID")?userId=${USER_ID}"

step "7d. Download the receipt with a pre-signed GET URL  (GET /expenses/{id}/receipt)"
api GET "/expenses/$(enc "$GROCERIES_ID")/receipt?userId=${USER_ID}"
curl -s -o /tmp/downloaded-receipt.png "$(field downloadUrl)"
echo "Original   sha256: $(sha256sum sample-receipt.png | cut -d' ' -f1)"
echo "Downloaded sha256: $(sha256sum /tmp/downloaded-receipt.png | cut -d' ' -f1)"

step "8. Monthly summary  (GET /summary?month=${MONTH} -> SummaryHandler)"
api GET "/summary?userId=${USER_ID}&month=${MONTH}"

step "9a. Month-end export: the EventBridge schedule that runs it on the 1st"
if aws scheduler get-schedule --name MonthlyExportSchedule \
     --query '{Name:Name,Schedule:ScheduleExpression,TimeZone:ScheduleExpressionTimezone,State:State,Target:Target.Arn}' \
     --output table 2>/dev/null; then :
else
  aws events describe-rule --name MonthlyExportRule \
    --query '{Name:Name,Schedule:ScheduleExpression,State:State}' --output table
fi

step "9b. Run MonthlyExport on demand for ${MONTH} (same function the schedule calls)"
echo "${GREEN}\$ aws lambda invoke --function-name MonthlyExport --payload '{\"month\":\"${MONTH}\"}' out.json${RESET}"
aws lambda invoke --function-name MonthlyExport --cli-binary-format raw-in-base64-out \
  --payload "{\"month\":\"${MONTH}\",\"source\":\"demo\"}" /tmp/export-result.json >/dev/null
pretty < /tmp/export-result.json

step "9c. Download the CSV  (GET /exports/${MONTH} -> pre-signed GET URL)"
api GET "/exports/${MONTH}?userId=${USER_ID}"
curl -s "$(field downloadUrl)" | column -s, -t 2>/dev/null || curl -s "$(field downloadUrl)"

step "10. Delete an expense  (DELETE /expenses/{id}), then confirm it is gone (404)"
api DELETE "/expenses/$(enc "$MOVIE_ID")?userId=${USER_ID}"
api GET "/expenses/$(enc "$MOVIE_ID")?userId=${USER_ID}"

step "11. CloudWatch Logs: ReceiptProcessor and MonthlyExport runs from this demo"
aws logs tail /aws/lambda/ReceiptProcessor --since 15m --format short | tail -8 || true
aws logs tail /aws/lambda/MonthlyExport --since 15m --format short | tail -6 || true
if aws logs describe-log-groups --log-group-name-prefix /aws/apigateway/ExpenseTrackerApi-access \
     --query 'logGroups[0].logGroupName' --output text 2>/dev/null | grep -q access; then
  echo "${DIM}API Gateway access log:${RESET}"
  aws logs tail /aws/apigateway/ExpenseTrackerApi-access --since 15m --format short | tail -5 || true
fi

echo; echo "${BOLD}${GREEN}Demo complete.${RESET}"
