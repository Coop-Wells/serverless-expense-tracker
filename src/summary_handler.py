"""SummaryHandler: GET /summary?userId=...&month=YYYY-MM

Runs one DynamoDB Query for the month's date range, then sums amounts by
category in memory. Returns total spend, per-category totals and the
transaction count.
"""
from collections import defaultdict
from decimal import Decimal

from common import (
    ApiError, month_range, query_expenses, query_params, respond, run,
    validate_month, validate_user_id,
)


def handler(event, context):
    return run("SummaryHandler", event, _route)


def _route(event):
    if event.get("resource") == "/summary" and event.get("httpMethod") == "GET":
        return summary(event)
    raise ApiError(404, f"No route for {event.get('httpMethod')} {event.get('resource')}")


def summary(event):
    params = query_params(event)
    user_id = validate_user_id(params.get("userId"))
    month = validate_month(params.get("month"))
    first_day, last_day = month_range(month)

    items = query_expenses(user_id, first_day, last_day)

    totals = defaultdict(Decimal)
    counts = defaultdict(int)
    for item in items:
        totals[item["category"]] += item["amount"]
        counts[item["category"]] += 1
    total = sum(totals.values(), Decimal("0"))

    by_category = [
        {
            "category": cat,
            "total": totals[cat],
            "count": counts[cat],
            "percentOfSpend": float(round(totals[cat] / total * 100, 1)) if total else 0.0,
        }
        for cat in sorted(totals, key=lambda c: totals[c], reverse=True)
    ]
    return respond(200, {
        "userId": user_id,
        "month": month,
        "from": first_day,
        "to": last_day,
        "totalSpend": total,
        "transactionCount": len(items),
        "byCategory": by_category,
    })
