"""MonthlyExport: invoked by EventBridge Scheduler on the 1st of each month.

Finds every user with expenses, queries each user's prior month, and writes
a CSV to exports/<userId>/<yyyy-mm>.csv in S3. Each object key is logged to
CloudWatch. The client downloads it through GET /exports/{month}.

For the demo it can also be run on demand with an input such as
{"month": "2026-10"} or {"month": "2026-10", "userId": "cooper"}.
"""
import csv
import io
from datetime import date, datetime, timezone

from common import (
    BUCKET_NAME, logger, month_range, query_expenses, s3, table,
    validate_month, validate_user_id,
)

CSV_COLUMNS = ["expenseId", "expenseDate", "category", "merchant", "amount", "note",
               "receiptStatus", "receiptKey", "createdAt", "updatedAt"]


def previous_month(today=None):
    today = today or datetime.now(timezone.utc).date()
    first_of_this_month = date(today.year, today.month, 1)
    last_month_day = date.fromordinal(first_of_this_month.toordinal() - 1)
    return last_month_day.strftime("%Y-%m")


def active_users():
    """Distinct userIds in the table (partition keys)."""
    users, kwargs = set(), {"ProjectionExpression": "userId"}
    while True:
        page = table.scan(**kwargs)
        users.update(item["userId"] for item in page.get("Items", []))
        if "LastEvaluatedKey" not in page:
            return sorted(users)
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def to_csv(items):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=CSV_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    for item in items:
        writer.writerow({col: item.get(col, "") for col in CSV_COLUMNS})
    return buffer.getvalue()


def handler(event, context):
    event = event or {}
    month = validate_month(event["month"]) if event.get("month") else previous_month()
    users = [validate_user_id(event["userId"])] if event.get("userId") else active_users()
    first_day, last_day = month_range(month)
    logger.info("MonthlyExport for %s (%s to %s), trigger=%s, users=%d",
                month, first_day, last_day, event.get("source", "manual"), len(users))

    exports = []
    for user_id in users:
        items = query_expenses(user_id, first_day, last_day)
        if not items:
            continue
        key = f"exports/{user_id}/{month}.csv"
        s3.put_object(
            Bucket=BUCKET_NAME,
            Key=key,
            Body=to_csv(items).encode("utf-8"),
            ContentType="text/csv",
        )
        total = sum(item["amount"] for item in items)
        logger.info("Wrote export s3://%s/%s (%d rows, total %s)", BUCKET_NAME, key, len(items), total)
        exports.append({"userId": user_id, "objectKey": key, "rows": len(items), "total": str(total)})

    return {"month": month, "usersChecked": len(users), "exportsWritten": len(exports), "exports": exports}
