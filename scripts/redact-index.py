#!/usr/bin/env python3
"""Clean the text already in the DailyDocuments index with the current redaction rules (src/dailydocuments/redact.py), and rebuild each
changed file's search vector from the cleaned text. Files in Google are not touched. Prints counts only, never text.
  .venv/bin/python scripts/redact-index.py
"""
import os
import sys
from pathlib import Path
for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
    os.environ.pop(k, None)
os.environ.setdefault("AWS_PROFILE", "website-deploy")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import boto3  # noqa: E402
from boto3.dynamodb.conditions import Key  # noqa: E402
from dailydocuments.aws import bedrock_embed  # noqa: E402
from dailydocuments.redact import redact  # noqa: E402
t = boto3.resource("dynamodb").Table("dailydocuments")
embed = bedrock_embed("amazon.titan-embed-text-v2:0")
items, start = [], None
while True:
    r = t.query(KeyConditionExpression=Key("PK").eq("USER#fred") & Key("SK").begins_with("FILE#"), **({"ExclusiveStartKey": start} if start else {}))
    items += r["Items"]
    start = r.get("LastEvaluatedKey")
    if not start:
        break
changed = 0
for i in items:
    clean = redact(i.get("text", ""), cells=i.get("kind") in ("sheet", "excel"))
    if clean != i.get("text", ""):
        i["text"] = clean
        i["emb"] = embed(f"{i.get('title', '')}\n{clean}")
        t.put_item(Item=i)
        changed += 1
print(f"{len(items)} files checked, {changed} cleaned")
