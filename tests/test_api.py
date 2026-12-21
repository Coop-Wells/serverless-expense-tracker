"""Edge-case tests. Start the local stack first:  python3 -I tests/local_stack.py &
Then run:  python3 tests/test_api.py
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
os.environ.setdefault("AWS_REGION", "us-east-1")

API = "http://127.0.0.1:5056/prod"
KEY = "local-test-key"
USER = "edge-tester"
failures = []


def call(method, path, body=None, key=KEY, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(API + path, data=data, method=method)
    if key:
        req.add_header("x-api-key", key)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def put_file(url, content, ctype):
    req = urllib.request.Request(url, data=content, method="PUT", headers={"Content-Type": ctype})
    with urllib.request.urlopen(req) as r:
        return r.status


def enc(x):
    return urllib.parse.quote(x, safe="")


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  -> {detail}" if not cond else ""))
    if not cond:
        failures.append(name)


def new_expense(**overrides):
    body = {"userId": USER, "amount": 10, "category": "food", "merchant": "M", "expenseDate": "2026-09-15"}
    body.update(overrides)
    status, item = call("POST", "/expenses", body)
    assert status == 201, item
    return item


# --- auth ---
check("missing API key -> 403", call("GET", f"/expenses?userId={USER}", key=None)[0] == 403)
check("wrong API key -> 403", call("GET", f"/expenses?userId={USER}", key="nope")[0] == 403)

# --- validation ---
check("invalid JSON -> 400", call("POST", "/expenses", raw=b"{not json")[0] == 400)
check("JSON array body -> 400", call("POST", "/expenses", raw=b"[1,2]")[0] == 400)
check("missing userId -> 400", call("POST", "/expenses", {"amount": 1, "category": "food", "merchant": "x", "expenseDate": "2026-09-01"})[0] == 400)
check("bad userId chars -> 400", call("GET", "/expenses?userId=../etc")[0] == 400)
check("zero amount -> 400", call("POST", "/expenses", {"userId": USER, "amount": 0, "category": "food", "merchant": "x", "expenseDate": "2026-09-01"})[0] == 400)
check("3-decimal amount -> 400", call("POST", "/expenses", {"userId": USER, "amount": 1.234, "category": "food", "merchant": "x", "expenseDate": "2026-09-01"})[0] == 400)
check("string amount -> 400", call("POST", "/expenses", {"userId": USER, "amount": "abc", "category": "food", "merchant": "x", "expenseDate": "2026-09-01"})[0] == 400)
check("boolean amount -> 400", call("POST", "/expenses", {"userId": USER, "amount": True, "category": "food", "merchant": "x", "expenseDate": "2026-09-01"})[0] == 400)
check("non-ISO date -> 400", call("POST", "/expenses", {"userId": USER, "amount": 1, "category": "food", "merchant": "x", "expenseDate": "09/01/2026"})[0] == 400)
check("missing merchant -> 400", call("POST", "/expenses", {"userId": USER, "amount": 1, "category": "food", "expenseDate": "2026-09-01"})[0] == 400)
check("category is case-insensitive", call("POST", "/expenses", {"userId": USER, "amount": 1, "category": "FOOD", "merchant": "x", "expenseDate": "2026-09-01"})[1].get("category") == "food")
check("from after to -> 400", call("GET", f"/expenses?userId={USER}&from=2026-10-01&to=2026-09-01")[0] == 400)
check("bad path id -> 400", call("GET", f"/expenses/not-an-id?userId={USER}")[0] == 400)
check("summary bad month -> 400", call("GET", f"/summary?userId={USER}&month=2026-13")[0] == 400)
check("update with no fields -> 400", call("PUT", f"/expenses/{enc(new_expense()['expenseId'])}", {"userId": USER})[0] == 400)

# --- range boundaries: both end dates are included ---
first = new_expense(expenseDate="2026-08-01", amount=1)
last = new_expense(expenseDate="2026-08-31", amount=2)
new_expense(expenseDate="2026-09-01", amount=4)
status, body = call("GET", f"/expenses?userId={USER}&from=2026-08-01&to=2026-08-31")
check("range includes first and last day only", status == 200 and body["count"] == 2, body.get("count"))
check("results sorted by date", [e["expenseDate"] for e in body["expenses"]] == ["2026-08-01", "2026-08-31"])
status, s = call("GET", f"/summary?userId={USER}&month=2026-08")
check("summary total for August = 3", s.get("totalSpend") == 3 and s.get("transactionCount") == 2, s)
status, s = call("GET", f"/summary?userId={USER}&month=2025-01")
check("empty month summary -> zeros", status == 200 and s["totalSpend"] == 0 and s["byCategory"] == [], s)

# --- receipts ---
exp = new_expense(expenseDate="2026-07-04")
eid = enc(exp["expenseId"])
check("receipt GET before upload -> 404", call("GET", f"/expenses/{eid}/receipt?userId={USER}")[0] == 404)
check("bad contentType -> 400", call("POST", f"/expenses/{eid}/receipt-url", {"userId": USER, "contentType": "text/html"})[0] == 400)
check("receipt-url for missing expense -> 404",
      call("POST", f"/expenses/{enc('2026-07-04#00000000-0000-0000-0000-000000000000')}/receipt-url",
           {"userId": USER, "contentType": "image/jpeg"})[0] == 404)
status, up = call("POST", f"/expenses/{eid}/receipt-url", {"userId": USER, "contentType": "image/jpeg"})
check("receipt-url -> pending", status == 200 and call("GET", f"/expenses/{eid}?userId={USER}")[1]["receiptStatus"] == "pending")
check("date change while pending -> 409", call("PUT", f"/expenses/{eid}", {"userId": USER, "expenseDate": "2026-07-05"})[0] == 409)
check("upload to S3 -> 200", put_file(up["uploadUrl"], b"\xff\xd8\xff fake jpeg", "image/jpeg") == 200)
for _ in range(20):
    rec = call("GET", f"/expenses/{eid}?userId={USER}")[1]
    if rec["receiptStatus"] == "attached":
        break
    time.sleep(0.5)
check("ReceiptProcessor attached it", rec["receiptStatus"] == "attached" and rec["receiptSize"] == 13 and rec["receiptKey"].endswith(".jpg"), rec)
moved = call("PUT", f"/expenses/{eid}", {"userId": USER, "expenseDate": "2026-07-06"})
check("date change after attach moves key, keeps receipt", moved[0] == 200 and moved[1]["expenseId"].startswith("2026-07-06#") and moved[1]["receiptStatus"] == "attached", moved)
check("old key gone after move", call("GET", f"/expenses/{eid}?userId={USER}")[0] == 404)
new_id = enc(moved[1]["expenseId"])
check("receipt still downloadable after move", call("GET", f"/expenses/{new_id}/receipt?userId={USER}")[0] == 200)
status, d = call("DELETE", f"/expenses/{new_id}?userId={USER}")
check("delete removes receipt object", status == 200 and d["receiptDeleted"] is True, d)
check("delete again -> 404", call("DELETE", f"/expenses/{new_id}?userId={USER}")[0] == 404)

# --- ReceiptProcessor directly: orphan + unrelated keys ---
os.environ.update({"AWS_ENDPOINT_URL": "http://127.0.0.1:5055", "AWS_ACCESS_KEY_ID": "test",
                   "AWS_SECRET_ACCESS_KEY": "test", "TABLE_NAME": "Expenses",
                   "BUCKET_NAME": "expense-receipts-123456789012"})
import receipt_processor  # noqa: E402
import monthly_export  # noqa: E402
from common import month_range, s3  # noqa: E402

s3.put_object(Bucket="expense-receipts-123456789012", Key="other/readme.txt", Body=b"x")
r = receipt_processor.process("expense-receipts-123456789012", "other/readme.txt")
check("processor skips non-receipt keys", r["status"] == "skipped")

# --- exports ---
check("export not generated yet -> 404", call("GET", f"/exports/2026-08?userId={USER}")[0] == 404)
out = monthly_export.handler({"month": "2026-08", "userId": USER}, None)
check("on-demand export writes 1 file", out["exportsWritten"] == 1, out)
status, ex = call("GET", f"/exports/2026-08?userId={USER}")
check("export download URL -> 200", status == 200 and ex["objectKey"] == f"exports/{USER}/2026-08.csv", ex)
csv_text = urllib.request.urlopen(ex["downloadUrl"]).read().decode()
check("CSV has header + 2 rows", len(csv_text.strip().splitlines()) == 3, csv_text)
out_all = monthly_export.handler({"month": "2026-08"}, None)
check("scheduled-style export finds active users", out_all["usersChecked"] >= 1 and out_all["exportsWritten"] >= 1, out_all)

# --- date helpers ---
check("previous_month Jan -> Dec", monthly_export.previous_month(date(2027, 1, 1)) == "2026-12")
check("previous_month Dec 1 -> Nov", monthly_export.previous_month(date(2026, 12, 1)) == "2026-11")
check("month_range Feb leap year", month_range("2028-02") == ("2028-02-01", "2028-02-29"))
check("month_range December", month_range("2026-12") == ("2026-12-01", "2026-12-31"))

print(f"\n{'ALL PASSED' if not failures else str(len(failures)) + ' FAILED: ' + ', '.join(failures)}")
sys.exit(1 if failures else 0)
