"""ReceiptUrlHandler: hands out 5-minute pre-signed S3 URLs.

Routes:
  POST /expenses/{id}/receipt-url   pre-signed PUT URL to upload a receipt
  GET  /expenses/{id}/receipt       pre-signed GET URL to download it
  GET  /exports/{month}             pre-signed GET URL for a month-end CSV

Clients never get bucket credentials; the file goes straight between the
client and S3 and never passes through Lambda or API Gateway.
"""
from botocore.exceptions import ClientError

from common import (
    BUCKET_NAME, RECEIPT_TYPES, URL_EXPIRY_SECONDS, ApiError, get_expense, now_iso,
    parse_body, path_expense_id, presign, query_params, respond, run, s3, table,
    validate_month, validate_user_id,
)


def handler(event, context):
    return run("ReceiptUrlHandler", event, _route)


def _route(event):
    method = event.get("httpMethod")
    resource = event.get("resource")
    if resource == "/expenses/{id}/receipt-url" and method == "POST":
        return upload_url(event)
    if resource == "/expenses/{id}/receipt" and method == "GET":
        return download_url(event)
    if resource == "/exports/{month}" and method == "GET":
        return export_url(event)
    raise ApiError(404, f"No route for {method} {resource}")


def upload_url(event):
    expense_id = path_expense_id(event)
    body = parse_body(event)
    user_id = validate_user_id(body.get("userId") or query_params(event).get("userId"))
    content_type = str(body.get("contentType") or "").strip().lower()
    if content_type not in RECEIPT_TYPES:
        raise ApiError(400, f"contentType must be one of: {', '.join(RECEIPT_TYPES)}")

    get_expense(user_id, expense_id)  # 404 if the expense does not exist

    key = f"receipts/{user_id}/{expense_id}.{RECEIPT_TYPES[content_type]}"
    url = presign("put_object", key, content_type)

    table.update_item(
        Key={"userId": user_id, "expenseId": expense_id},
        UpdateExpression="SET receiptStatus = :p, updatedAt = :t",
        ExpressionAttributeValues={":p": "pending", ":t": now_iso()},
        ConditionExpression="attribute_exists(expenseId)",
    )
    return respond(200, {
        "expenseId": expense_id,
        "receiptStatus": "pending",
        "objectKey": key,
        "uploadUrl": url,
        "method": "PUT",
        "requiredHeaders": {"Content-Type": content_type},
        "expiresInSeconds": URL_EXPIRY_SECONDS,
    })


def download_url(event):
    expense_id = path_expense_id(event)
    user_id = validate_user_id(query_params(event).get("userId"))
    item = get_expense(user_id, expense_id)
    if item.get("receiptStatus") != "attached" or not item.get("receiptKey"):
        raise ApiError(404, f"No receipt attached to expense {expense_id} "
                            f"(receiptStatus = {item.get('receiptStatus', 'none')})")
    return respond(200, {
        "expenseId": expense_id,
        "objectKey": item["receiptKey"],
        "contentType": item.get("receiptContentType"),
        "sizeBytes": item.get("receiptSize"),
        "downloadUrl": presign("get_object", item["receiptKey"]),
        "method": "GET",
        "expiresInSeconds": URL_EXPIRY_SECONDS,
    })


def export_url(event):
    month = validate_month((event.get("pathParameters") or {}).get("month"))
    user_id = validate_user_id(query_params(event).get("userId"))
    key = f"exports/{user_id}/{month}.csv"
    try:
        head = s3.head_object(Bucket=BUCKET_NAME, Key=key)
    except ClientError as exc:
        if exc.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            raise ApiError(404, f"No export for {user_id} in {month} yet")
        raise
    return respond(200, {
        "userId": user_id,
        "month": month,
        "objectKey": key,
        "sizeBytes": head.get("ContentLength"),
        "downloadUrl": presign("get_object", key),
        "method": "GET",
        "expiresInSeconds": URL_EXPIRY_SECONDS,
    })
