"""ExpenseHandler: create, read, update, delete and list expense records.

Routes (API Gateway REST API, Lambda proxy integration):
  POST   /expenses                       create an expense
  GET    /expenses?userId&from&to&category  list by date range and category
  GET    /expenses/{id}?userId           read one expense
  PUT    /expenses/{id}                  update fields (userId in body)
  DELETE /expenses/{id}?userId           delete an expense and its receipt
"""
import uuid

from botocore.exceptions import ClientError

from common import (
    BUCKET_NAME, ApiError, get_expense, logger, now_iso, parse_body, path_expense_id,
    query_expenses, query_params, respond, run, s3, table, validate_amount,
    validate_category, validate_date, validate_text, validate_user_id,
)

UPDATABLE_FIELDS = ("amount", "category", "merchant", "expenseDate", "note")


def handler(event, context):
    return run("ExpenseHandler", event, _route)


def _route(event):
    method = event.get("httpMethod")
    resource = event.get("resource")
    if resource == "/expenses" and method == "POST":
        return create_expense(event)
    if resource == "/expenses" and method == "GET":
        return list_expenses(event)
    if resource == "/expenses/{id}" and method == "GET":
        return read_expense(event)
    if resource == "/expenses/{id}" and method == "PUT":
        return update_expense(event)
    if resource == "/expenses/{id}" and method == "DELETE":
        return delete_expense(event)
    raise ApiError(404, f"No route for {method} {resource}")


def create_expense(event):
    body = parse_body(event)
    user_id = validate_user_id(body.get("userId"))
    amount = validate_amount(body.get("amount"))
    category = validate_category(body.get("category"))
    merchant = validate_text(body.get("merchant"), "merchant", 100, required=True)
    expense_date = validate_date(body.get("expenseDate"))
    note = validate_text(body.get("note"), "note", 500, required=False)

    timestamp = now_iso()
    item = {
        "userId": user_id,
        "expenseId": f"{expense_date}#{uuid.uuid4()}",
        "amount": amount,
        "category": category,
        "merchant": merchant,
        "expenseDate": expense_date,
        "note": note,
        "receiptStatus": "none",
        "createdAt": timestamp,
        "updatedAt": timestamp,
    }
    table.put_item(Item=item, ConditionExpression="attribute_not_exists(expenseId)")
    logger.info("Created expense %s for %s", item["expenseId"], user_id)
    return respond(201, item)


def list_expenses(event):
    params = query_params(event)
    user_id = validate_user_id(params.get("userId"))
    date_from = validate_date(params["from"], "from") if params.get("from") else "0000-00-00"
    date_to = validate_date(params["to"], "to") if params.get("to") else "9999-12-31"
    if date_from > date_to:
        raise ApiError(400, "from must be on or before to")
    category = validate_category(params["category"]) if params.get("category") else None

    items = query_expenses(user_id, date_from, date_to, category)
    return respond(200, {
        "userId": user_id,
        "from": params.get("from"),
        "to": params.get("to"),
        "category": category,
        "count": len(items),
        "expenses": items,
    })


def read_expense(event):
    expense_id = path_expense_id(event)
    user_id = validate_user_id(query_params(event).get("userId"))
    return respond(200, get_expense(user_id, expense_id))


def update_expense(event):
    expense_id = path_expense_id(event)
    body = parse_body(event)
    user_id = validate_user_id(body.get("userId") or query_params(event).get("userId"))

    changes = {}
    if "amount" in body:
        changes["amount"] = validate_amount(body["amount"])
    if "category" in body:
        changes["category"] = validate_category(body["category"])
    if "merchant" in body:
        changes["merchant"] = validate_text(body["merchant"], "merchant", 100, required=True)
    if "expenseDate" in body:
        changes["expenseDate"] = validate_date(body["expenseDate"])
    if "note" in body:
        changes["note"] = validate_text(body["note"], "note", 500, required=False)
    if not changes:
        raise ApiError(400, f"Provide at least one field to update: {', '.join(UPDATABLE_FIELDS)}")

    current = get_expense(user_id, expense_id)
    timestamp = now_iso()

    new_date = changes.get("expenseDate")
    if new_date and new_date != current["expenseDate"]:
        # The date is part of the sort key, so moving it means a new key.
        # Delete + put in one transaction so the record is never lost or duplicated.
        # (The resource's client serializes plain Python values, like table.put_item.)
        if current.get("receiptStatus") == "pending":
            raise ApiError(409, "Finish or retry the pending receipt upload before changing the date")
        new_item = {**current, **changes, "updatedAt": timestamp}
        new_item["expenseId"] = f"{new_date}#{expense_id.split('#', 1)[1]}"
        table.meta.client.transact_write_items(TransactItems=[
            {"Delete": {
                "TableName": table.name,
                "Key": {"userId": user_id, "expenseId": expense_id},
                "ConditionExpression": "attribute_exists(expenseId)",
            }},
            {"Put": {
                "TableName": table.name,
                "Item": new_item,
                "ConditionExpression": "attribute_not_exists(expenseId)",
            }},
        ])
        logger.info("Moved expense %s -> %s", expense_id, new_item["expenseId"])
        return respond(200, new_item)

    changes["updatedAt"] = timestamp
    names = {f"#{k}": k for k in changes}
    values = {f":{k}": v for k, v in changes.items()}
    result = table.update_item(
        Key={"userId": user_id, "expenseId": expense_id},
        UpdateExpression="SET " + ", ".join(f"#{k} = :{k}" for k in changes),
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
        ConditionExpression="attribute_exists(expenseId)",
        ReturnValues="ALL_NEW",
    )
    return respond(200, result["Attributes"])


def delete_expense(event):
    expense_id = path_expense_id(event)
    user_id = validate_user_id(query_params(event).get("userId"))
    try:
        old = table.delete_item(
            Key={"userId": user_id, "expenseId": expense_id},
            ConditionExpression="attribute_exists(expenseId)",
            ReturnValues="ALL_OLD",
        )["Attributes"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise ApiError(404, f"Expense {expense_id} not found for user {user_id}")
        raise

    receipt_key = old.get("receiptKey")
    if receipt_key:
        s3.delete_object(Bucket=BUCKET_NAME, Key=receipt_key)
    return respond(200, {"deleted": expense_id, "userId": user_id, "receiptDeleted": bool(receipt_key)})
