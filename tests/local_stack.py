"""Local test harness: runs the real Lambda handlers against mocked AWS.

- moto server stands in for DynamoDB and S3 (real HTTP, so pre-signed URLs work with curl)
- a small Flask app stands in for API Gateway: same routes, x-api-key check, Lambda proxy events
- a watcher thread stands in for the S3 -> ReceiptProcessor event notification

Usage: python3 -I tests/local_stack.py   (serves the fake API on http://127.0.0.1:5056/prod)
"""
import json
import os
import sys
import threading
import time
from urllib.parse import quote_plus

MOTO_PORT, API_PORT = 5055, 5056
os.environ.update({
    "AWS_ENDPOINT_URL": f"http://127.0.0.1:{MOTO_PORT}",
    "AWS_ACCESS_KEY_ID": "test", "AWS_SECRET_ACCESS_KEY": "test",
    "AWS_REGION": "us-east-1", "AWS_DEFAULT_REGION": "us-east-1",
    "TABLE_NAME": "Expenses", "BUCKET_NAME": "expense-receipts-123456789012",
    "URL_EXPIRY_SECONDS": "300",
})
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from moto.server import ThreadedMotoServer  # noqa: E402

moto = ThreadedMotoServer(port=MOTO_PORT, verbose=False)
moto.start()

import boto3  # noqa: E402

boto3.client("dynamodb").create_table(
    TableName="Expenses", BillingMode="PAY_PER_REQUEST",
    AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"},
                          {"AttributeName": "expenseId", "AttributeType": "S"}],
    KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"},
               {"AttributeName": "expenseId", "KeyType": "RANGE"}],
)
s3 = boto3.client("s3")
s3.create_bucket(Bucket=os.environ["BUCKET_NAME"])

import expense_handler, monthly_export, receipt_processor, receipt_url_handler, summary_handler  # noqa: E402,E401
from flask import Flask, Response, request  # noqa: E402

API_KEY = "local-test-key"
ROUTES = {
    ("POST", "/expenses"): expense_handler,
    ("GET", "/expenses"): expense_handler,
    ("GET", "/expenses/{id}"): expense_handler,
    ("PUT", "/expenses/{id}"): expense_handler,
    ("DELETE", "/expenses/{id}"): expense_handler,
    ("POST", "/expenses/{id}/receipt-url"): receipt_url_handler,
    ("GET", "/expenses/{id}/receipt"): receipt_url_handler,
    ("GET", "/summary"): summary_handler,
    ("GET", "/exports/{month}"): receipt_url_handler,
}
app = Flask(__name__)


def match(path):
    parts = path.strip("/").split("/")
    for (method, template), fn in ROUTES.items():
        t_parts = template.strip("/").split("/")
        if len(t_parts) != len(parts):
            continue
        params = {}
        for t, p in zip(t_parts, parts):
            if t.startswith("{"):
                params[t[1:-1]] = p
            elif t != p:
                break
        else:
            yield method, template, fn, params


@app.route("/prod/<path:path>", methods=["GET", "POST", "PUT", "DELETE"])
def gateway(path):
    if request.headers.get("x-api-key") != API_KEY:
        return Response(json.dumps({"message": "Forbidden"}), 403, mimetype="application/json")
    raw_path = request.environ.get("RAW_URI", request.path).split("?")[0][len("/prod"):]
    candidates = list(match(raw_path))
    for method, template, fn, params in candidates:
        if method == request.method:
            event = {
                "resource": template, "path": raw_path, "httpMethod": request.method,
                "headers": dict(request.headers),
                "queryStringParameters": dict(request.args) or None,
                "pathParameters": params or None,
                "body": request.get_data(as_text=True) or None,
                "isBase64Encoded": False,
                "requestContext": {"requestId": f"local-{time.time_ns()}"},
            }
            result = fn.handler(event, None)
            return Response(result["body"], result["statusCode"], headers=result["headers"])
    if candidates:
        return Response(json.dumps({"message": "Missing Authentication Token"}), 403, mimetype="application/json")
    return Response(json.dumps({"message": "Missing Authentication Token"}), 403, mimetype="application/json")


@app.route("/__invoke/MonthlyExport", methods=["POST"])
def invoke_export():
    return Response(json.dumps(monthly_export.handler(request.get_json(force=True), None)), 200,
                    mimetype="application/json")


def s3_notifications():
    """Poll the bucket and fire ReceiptProcessor for each new receipts/ object, like S3 events do."""
    seen = {}
    while True:
        try:
            for obj in s3.list_objects_v2(Bucket=os.environ["BUCKET_NAME"], Prefix="receipts/").get("Contents", []):
                if seen.get(obj["Key"]) != obj["ETag"]:
                    seen[obj["Key"]] = obj["ETag"]
                    event = {"Records": [{
                        "eventSource": "aws:s3", "eventName": "ObjectCreated:Put",
                        "s3": {"bucket": {"name": os.environ["BUCKET_NAME"]},
                               "object": {"key": quote_plus(obj["Key"], safe="/"), "size": obj["Size"]}},
                    }]}
                    print("S3 event ->", receipt_processor.handler(event, None), flush=True)
        except Exception as exc:  # keep the watcher alive
            print("watcher error", exc, flush=True)
        time.sleep(0.5)


if __name__ == "__main__":
    threading.Thread(target=s3_notifications, daemon=True).start()
    app.run(port=API_PORT, threaded=True)
