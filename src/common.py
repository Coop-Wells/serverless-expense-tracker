"""Shared helpers for every Lambda function in the Expense Tracking Backend.

Holds the AWS clients, input validation, JSON responses and the DynamoDB
query that the list, summary and export features all rely on.
"""
import json
import logging
import os
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import unquote

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.config import Config

logger = logging.getLogger()
logger.setLevel(logging.INFO)

TABLE_NAME = os.environ.get("TABLE_NAME", "Expenses")
BUCKET_NAME = os.environ.get("BUCKET_NAME", "")
URL_EXPIRY_SECONDS = int(os.environ.get("URL_EXPIRY_SECONDS", "300"))  # 5 minutes

ALLOWED_CATEGORIES = [
    "food", "groceries", "transportation", "housing", "utilities",
    "entertainment", "health", "shopping", "travel", "education", "other",
]

# Receipt content types the API accepts, mapped to the file extension used in the S3 key.
RECEIPT_TYPES = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/heic": "heic",
    "application/pdf": "pdf",
}

USER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
EXPENSE_ID_RE = re.compile(r"^\d{4}-\d{2}-\d{2}#[0-9a-f-]{36}$")

_region = os.environ.get("AWS_REGION", "us-east-1")
_local_endpoint = os.environ.get("AWS_ENDPOINT_URL")  # only set when testing locally

dynamodb = boto3.resource("dynamodb", region_name=_region)
table = dynamodb.Table(TABLE_NAME)

# SigV4 + the regional endpoint so pre-signed URLs work right after the bucket is created.
s3 = boto3.client(
    "s3",
    region_name=_region,
    endpoint_url=_local_endpoint or f"https://s3.{_region}.amazonaws.com",
    config=Config(
        signature_version="s3v4",
        s3={"addressing_style": "path" if _local_endpoint else "virtual"},
    ),
)


class ApiError(Exception):
    """An error that maps straight to an HTTP status and a JSON message."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def _json_default(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() and "." not in str(value) else float(value)
    raise TypeError(f"Not JSON serializable: {type(value)}")


def respond(status, body):
    """Lambda proxy integration response."""
    return {
        "statusCode": status,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",
        },
        "body": json.dumps(body, default=_json_default),
    }


def error(status, message):
    return respond(status, {"error": message, "status": status})


def run(handler_name, event, route):
    """Run a request handler and turn exceptions into structured JSON errors.

    400 = validation, 404 = missing expense, 409 = conflicting state,
    500 = anything unexpected. Every error is logged to CloudWatch.
    """
    logger.info(json.dumps({
        "handler": handler_name,
        "method": event.get("httpMethod"),
        "resource": event.get("resource"),
        "requestId": (event.get("requestContext") or {}).get("requestId"),
    }))
    try:
        return route(event)
    except ApiError as exc:
        logger.warning("%s %s: %s", handler_name, exc.status, exc.message)
        return error(exc.status, exc.message)
    except Exception:  # noqa: BLE001 - last-resort handler, logged with stack trace
        logger.exception("%s unexpected failure", handler_name)
        return error(500, "Internal server error")


# ---------- request parsing ----------

def parse_body(event):
    raw = event.get("body")
    if raw in (None, ""):
        return {}
    if event.get("isBase64Encoded"):
        import base64
        raw = base64.b64decode(raw).decode("utf-8")
    try:
        body = json.loads(raw, parse_float=Decimal)
    except (ValueError, TypeError):
        raise ApiError(400, "Request body must be valid JSON")
    if not isinstance(body, dict):
        raise ApiError(400, "Request body must be a JSON object")
    return body


def query_params(event):
    return event.get("queryStringParameters") or {}


def path_expense_id(event):
    raw = (event.get("pathParameters") or {}).get("id") or ""
    expense_id = unquote(raw)  # clients send '#' as %23
    if not EXPENSE_ID_RE.match(expense_id):
        raise ApiError(400, "Expense id must look like YYYY-MM-DD#<uuid> (URL-encode '#' as %23)")
    return expense_id


# ---------- validation ----------

def validate_user_id(value):
    if not isinstance(value, str) or not USER_ID_RE.match(value):
        raise ApiError(400, "userId is required (1-64 letters, digits, '-' or '_')")
    return value


def validate_amount(value):
    if isinstance(value, bool) or value is None:
        raise ApiError(400, "amount must be a positive number")
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ApiError(400, "amount must be a positive number")
    if not amount.is_finite() or amount <= 0:
        raise ApiError(400, "amount must be a positive number")
    if amount.as_tuple().exponent < -2:
        raise ApiError(400, "amount can have at most 2 decimal places")
    if amount > Decimal("1000000"):
        raise ApiError(400, "amount must be 1,000,000 or less")
    return amount


def validate_date(value, field="expenseDate"):
    if not isinstance(value, str) or not DATE_RE.match(value):
        raise ApiError(400, f"{field} must be an ISO-8601 date (YYYY-MM-DD)")
    try:
        date.fromisoformat(value)
    except ValueError:
        raise ApiError(400, f"{field} is not a real calendar date")
    return value


def validate_month(value):
    if not isinstance(value, str) or not MONTH_RE.match(value):
        raise ApiError(400, "month must be in YYYY-MM format")
    return value


def validate_category(value):
    if not isinstance(value, str) or value.strip().lower() not in ALLOWED_CATEGORIES:
        raise ApiError(400, f"category must be one of: {', '.join(ALLOWED_CATEGORIES)}")
    return value.strip().lower()


def validate_text(value, field, max_len, required):
    if value is None or value == "":
        if required:
            raise ApiError(400, f"{field} is required")
        return ""
    if not isinstance(value, str):
        raise ApiError(400, f"{field} must be a string")
    value = value.strip()
    if required and not value:
        raise ApiError(400, f"{field} is required")
    if len(value) > max_len:
        raise ApiError(400, f"{field} must be {max_len} characters or fewer")
    return value


# ---------- data access ----------

def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_expense(user_id, expense_id):
    item = table.get_item(Key={"userId": user_id, "expenseId": expense_id}).get("Item")
    if not item:
        raise ApiError(404, f"Expense {expense_id} not found for user {user_id}")
    return item


def query_expenses(user_id, date_from="0000-00-00", date_to="9999-12-31", category=None):
    """One Query on userId with expenseId BETWEEN from AND to~.

    expenseId is '<date>#<uuid>', and '~' sorts after '#', so 'to~' includes
    every expense on the end date. Results come back in date order.
    """
    kwargs = {
        "KeyConditionExpression": Key("userId").eq(user_id)
        & Key("expenseId").between(date_from, f"{date_to}~"),
    }
    if category:
        kwargs["FilterExpression"] = Attr("category").eq(category)
    items = []
    while True:
        page = table.query(**kwargs)
        items.extend(page.get("Items", []))
        if "LastEvaluatedKey" not in page:
            return items
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def month_range(month):
    """'2026-10' -> ('2026-10-01', '2026-10-31')."""
    year, mon = (int(part) for part in month.split("-"))
    start = date(year, mon, 1)
    end = date(year + (mon == 12), 1 if mon == 12 else mon + 1, 1)
    last = date.fromordinal(end.toordinal() - 1)
    return start.isoformat(), last.isoformat()


def presign(method, key, content_type=None):
    params = {"Bucket": BUCKET_NAME, "Key": key}
    if content_type:
        params["ContentType"] = content_type
    return s3.generate_presigned_url(method, Params=params, ExpiresIn=URL_EXPIRY_SECONDS)
