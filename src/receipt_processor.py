"""ReceiptProcessor: triggered by S3 ObjectCreated events on the receipts/ prefix.

Parses userId and expenseId from the key receipts/<userId>/<expenseId>.<ext>,
reads the object's size and content type, and links the file to its expense
record (receiptKey, receiptSize, receiptStatus = "attached").

If processing fails the exception is logged and re-raised, so the record stays
"pending" and the client can retry the upload.
"""
from urllib.parse import unquote_plus

from botocore.exceptions import ClientError

from common import EXPENSE_ID_RE, USER_ID_RE, logger, now_iso, s3, table


def handler(event, context):
    results = []
    for record in event.get("Records", []):
        bucket = record["s3"]["bucket"]["name"]
        key = unquote_plus(record["s3"]["object"]["key"])  # S3 URL-encodes keys in events
        results.append(process(bucket, key))
    return {"processed": results}


def process(bucket, key):
    parts = key.split("/")
    if len(parts) != 3 or parts[0] != "receipts" or "." not in parts[2]:
        logger.warning("Skipping object with unexpected key: %s", key)
        return {"key": key, "status": "skipped"}

    user_id = parts[1]
    expense_id = parts[2].rsplit(".", 1)[0]
    if not USER_ID_RE.match(user_id) or not EXPENSE_ID_RE.match(expense_id):
        logger.warning("Skipping object with invalid ids: %s", key)
        return {"key": key, "status": "skipped"}

    head = s3.head_object(Bucket=bucket, Key=key)
    size = head["ContentLength"]
    content_type = head.get("ContentType", "application/octet-stream")

    try:
        table.update_item(
            Key={"userId": user_id, "expenseId": expense_id},
            UpdateExpression=("SET receiptKey = :k, receiptSize = :s, receiptContentType = :c, "
                              "receiptStatus = :a, updatedAt = :t"),
            ExpressionAttributeValues={
                ":k": key, ":s": size, ":c": content_type,
                ":a": "attached", ":t": now_iso(),
            },
            ConditionExpression="attribute_exists(expenseId)",
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            # The expense was deleted or moved before the upload finished.
            logger.warning("No expense record for %s; receipt not linked", key)
            return {"key": key, "status": "orphaned"}
        logger.exception("Failed to link receipt %s; record stays pending", key)
        raise

    logger.info("Linked receipt %s (%d bytes, %s) to %s/%s",
                key, size, content_type, user_id, expense_id)
    return {"key": key, "status": "attached", "size": size}
