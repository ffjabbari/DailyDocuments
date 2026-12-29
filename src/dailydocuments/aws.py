"""AWS adapters: the index table, DailyNotes' table (read only), Bedrock, settings and secrets in SSM, the event bus."""
from __future__ import annotations
import json
import os
import struct
import time
from typing import Any
PREFIX = "/daily/dailydocuments/"
_settings: dict[str, dict[str, Any]] = {}
DEFAULTS = {
    "features/draft/enabled": "true",
    "features/ask/enabled": "true",
    "features/propose/enabled": "true",
    "features/export/enabled": "true",
    "agent/model": "us.amazon.nova-lite-v1:0",
    "agent/embed-model": "amazon.titan-embed-text-v2:0",
}
REFRESH_TOKEN = "secret/google/refresh-token"


def settings(ssm=None, prefix: str = PREFIX, ttl: float = 60.0) -> dict[str, str]:
    """SSM parameters under the prefix (secrets decrypted), cached for a minute, over the defaults."""
    cached = _settings.get(prefix)
    if cached and time.monotonic() - cached["at"] < ttl:
        return cached["values"]
    values = dict(DEFAULTS) if prefix == PREFIX else {}
    try:
        import boto3
        ssm = ssm or boto3.client("ssm")
        token = None
        while True:
            r = ssm.get_parameters_by_path(Path=prefix, Recursive=True, WithDecryption=True, **({"NextToken": token} if token else {}))
            for p in r["Parameters"]:
                values[p["Name"][len(prefix):]] = p["Value"]
            token = r.get("NextToken")
            if not token:
                break
    except Exception:  # noqa: BLE001, S110 - settings unreachable: run on the defaults
        pass
    _settings[prefix] = {"at": time.monotonic(), "values": values}
    return values


def put_secret(key: str, value: str | None, ssm=None) -> None:
    """Only the Google refresh token is written by the app (IAM allows that one parameter). None deletes it."""
    import boto3
    if key != REFRESH_TOKEN:
        raise ValueError("only the Google refresh token is written here")
    c = ssm or boto3.client("ssm")
    if value is None:
        try:
            c.delete_parameter(Name=PREFIX + key)
        except c.exceptions.ParameterNotFound:
            pass
    else:
        c.put_parameter(Name=PREFIX + key, Value=value, Type="SecureString", Overwrite=True)
    _settings.pop(PREFIX, None)


class DynamoTable:
    def __init__(self, name: str, client=None):
        import boto3
        self.t = (client or boto3.resource("dynamodb")).Table(name)

    def put(self, item: dict, if_absent: bool = False) -> bool:
        from botocore.exceptions import ClientError
        kw = {"ConditionExpression": "attribute_not_exists(PK)"} if if_absent else {}
        try:
            self.t.put_item(Item={k: v for k, v in item.items() if v is not None}, **kw)
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def get(self, pk: str, sk: str) -> dict | None:
        item = self.t.get_item(Key={"PK": pk, "SK": sk}).get("Item")
        return _plain(item) if item else None

    def delete(self, pk: str, sk: str) -> None:
        self.t.delete_item(Key={"PK": pk, "SK": sk})

    def query(self, pk: str, sk_prefix: str = "") -> list[dict]:
        from boto3.dynamodb.conditions import Key
        cond = Key("PK").eq(pk) & Key("SK").begins_with(sk_prefix) if sk_prefix else Key("PK").eq(pk)
        out, start = [], None
        while True:
            r = self.t.query(KeyConditionExpression=cond, **({"ExclusiveStartKey": start} if start else {}))
            out += [_plain(i) for i in r["Items"]]
            start = r.get("LastEvaluatedKey")
            if not start:
                return out


def _plain(item: dict) -> dict:
    from decimal import Decimal

    def conv(v):
        if isinstance(v, Decimal):
            return int(v) if v == v.to_integral_value() else float(v)
        if isinstance(v, list):
            return [conv(x) for x in v]
        if isinstance(v, dict):
            return {k: conv(x) for k, x in v.items()}
        if hasattr(v, "value") and isinstance(v.value, bytes):
            return v.value
        return v
    return {k: conv(v) for k, v in item.items()}


def bedrock_model(model_id: str, client=None, max_tokens: int = 1500):
    import boto3
    c = client or boto3.client("bedrock-runtime")

    def call(prompt: str) -> str:
        r = c.converse(modelId=model_id, messages=[{"role": "user", "content": [{"text": prompt}]}],
                       inferenceConfig={"maxTokens": max_tokens, "temperature": 0.2})
        return r["output"]["message"]["content"][0]["text"]
    return call


def bedrock_embed(model_id: str, client=None):
    import boto3
    c = client or boto3.client("bedrock-runtime")

    def embed(text: str) -> bytes:
        r = c.invoke_model(modelId=model_id, body=json.dumps({"inputText": (text or " ")[:8000], "dimensions": 512, "normalize": True}))
        vec = json.loads(r["body"].read())["embedding"]
        return struct.pack(f"<{len(vec)}f", *vec)
    return embed


def put_events(entries: list[dict], bus: str | None = None, client=None) -> None:
    import boto3
    bus = bus or os.environ["BUS_NAME"]
    c = client or boto3.client("events")
    for i in range(0, len(entries), 10):
        r = c.put_events(Entries=[{"EventBusName": bus, "Source": "dailydocuments", "DetailType": e["type"], "Detail": json.dumps(e)} for e in entries[i:i + 10]])
        if r.get("FailedEntryCount"):
            raise RuntimeError(f"the bus refused {r['FailedEntryCount']} event(s)")


def invoke_async(function: str, payload: dict, client=None) -> None:
    import boto3
    (client or boto3.client("lambda")).invoke(FunctionName=function, InvocationType="Event", Payload=json.dumps(payload).encode())
