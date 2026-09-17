#!/usr/bin/env python3
"""CamAPS companion poller for AWS Lambda (eu-west-2).

Cognito user pool stays in eu-west-1. Secrets come from Secrets Manager.
Never logs tokens or passwords.
"""
from __future__ import annotations

import json
import os
import time
import traceback
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import boto3
import requests
from botocore.config import Config
from botocore.exceptions import ClientError
from pycognito import Cognito

COGNITO_REGION = os.environ["CAMAPS_COGNITO_REGION"]
USER_POOL_ID = os.environ["CAMAPS_COGNITO_USER_POOL_ID"]
CLIENT_ID = os.environ["CAMAPS_COGNITO_CLIENT_ID"]
IDENTITY_POOL_ID = os.environ["CAMAPS_COGNITO_IDENTITY_POOL_ID"]
TABLE = os.environ.get("CAMAPS_DYNAMODB_TABLE", "LibVal")
EMAIL = os.environ["CAMAPS_COMPANION_EMAIL"]
NS_ENDPOINT = os.environ["CONNECT_NIGHTSCOUT_ENDPOINT"].rstrip("/")
SECRET_ARN = os.environ["CAMAPS_SECRET_ARN"]
DEVICE = os.environ.get("CAMAPS_NS_DEVICE", "camaps-companion")
IDP = f"cognito-idp.{COGNITO_REGION}.amazonaws.com/{USER_POOL_ID}"
ANDROID_UA = "aws-sdk-android/2.81.0 Linux/4.9.191 Dalvik/2.1.0/0 en_GB"

GLUCOSE_KEYS = (
    "sgv", "glucose", "glucoseValue", "glucoseMmol", "glucoseMgdl",
    "bg", "bgValue", "reading", "cgm", "mmol", "mgdl", "value",
)
TIME_KEYS = (
    "date", "dateString", "timestamp", "time", "mills",
    "createdAt", "updatedAt", "eventTime", "readingTime",
)


def log(msg: str) -> None:
    print(msg, flush=True)


def secrets() -> dict[str, str]:
    sm = boto3.client("secretsmanager")
    raw = sm.get_secret_value(SecretId=SECRET_ARN)["SecretString"]
    data = json.loads(raw)
    return {
        "password": data["companion_password"],
        "ns_secret": data["nightscout_api_secret"],
    }


def unwrap(value: Any) -> Any:
    if isinstance(value, dict) and len(value) == 1:
        k, v = next(iter(value.items()))
        if k == "N":
            return float(v)
        if k == "BOOL":
            return bool(v)
        if k == "NULL":
            return None
        if k == "S":
            return v
        if k == "M":
            return {ik: unwrap(iv) for ik, iv in v.items()}
        if k == "L":
            return [unwrap(i) for i in v]
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {ik: unwrap(iv) for ik, iv in value.items()}
    if isinstance(value, list):
        return [unwrap(i) for i in value]
    return value


def flatten(item: dict[str, Any]) -> dict[str, Any]:
    return {k: unwrap(v) for k, v in item.items()}


def login(password: str):
    cfg = Config(user_agent=ANDROID_UA)
    idp = boto3.client("cognito-idp", region_name=COGNITO_REGION, config=cfg)
    user = Cognito(
        USER_POOL_ID,
        CLIENT_ID,
        username=EMAIL,
        user_pool_region=COGNITO_REGION,
        client=idp,
    )
    user.authenticate(password=password)
    if not user.id_token:
        raise RuntimeError("Cognito login returned no id_token")
    ident = boto3.client("cognito-identity", region_name=COGNITO_REGION, config=cfg)
    logins = {IDP: user.id_token}
    identity_id = ident.get_id(IdentityPoolId=IDENTITY_POOL_ID, Logins=logins)["IdentityId"]
    creds = ident.get_credentials_for_identity(IdentityId=identity_id, Logins=logins)["Credentials"]
    session = boto3.Session(
        aws_access_key_id=creds["AccessKeyId"],
        aws_secret_access_key=creds["SecretKey"],
        aws_session_token=creds["SessionToken"],
        region_name=COGNITO_REGION,
    )
    log(f"cognito ok identity={identity_id}")
    return identity_id, session


def mmol_to_mgdl(v: float) -> int:
    return int(round(v * 18.0))


def extract_sgv(flat: dict[str, Any]) -> tuple[int | None, str]:
    units = str(flat.get("glucoseUnits") or flat.get("units") or "").lower()
    for key in GLUCOSE_KEYS:
        if key not in flat:
            continue
        try:
            raw = float(flat[key])
        except (TypeError, ValueError):
            continue
        if raw <= 0:
            continue
        if "mmol" in units or key.lower().endswith("mmol") or (raw < 30 and "mg" not in units):
            return mmol_to_mgdl(raw), key
        return int(round(raw)), key
    return None, ""


def extract_date_ms(flat: dict[str, Any]) -> int | None:
    for key in TIME_KEYS:
        if key not in flat:
            continue
        v = flat[key]
        if isinstance(v, (int, float)):
            n = int(v)
            if n < 10_000_000_000:
                n *= 1000
            if key == "ttl" and n < 10_000_000_000_000:
                continue
            return n
        if isinstance(v, str):
            try:
                dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
                return int(dt.timestamp() * 1000)
            except ValueError:
                continue
    return None


def to_entry(flat: dict[str, Any]) -> dict[str, Any] | None:
    sgv, gkey = extract_sgv(flat)
    if sgv is None:
        return None
    mills = extract_date_ms(flat) or int(time.time() * 1000)
    return {
        "type": "sgv",
        "sgv": sgv,
        "date": mills,
        "dateString": datetime.fromtimestamp(mills / 1000, tz=timezone.utc).isoformat(),
        "device": DEVICE,
        "direction": "NONE",
        "source": gkey,
    }


def post_entries(ns_secret: str, entries: list[dict[str, Any]]) -> None:
    if not entries:
        return
    r = requests.post(
        f"{NS_ENDPOINT}/api/v1/entries.json",
        headers={"api-secret": ns_secret, "Content-Type": "application/json"},
        data=json.dumps(entries),
        timeout=20,
    )
    if r.status_code >= 300:
        raise RuntimeError(f"nightscout POST {r.status_code}: {r.text[:300]}")
    log(f"nightscout accepted {len(entries)} entries")


def fetch_items(ddb, identity_id: str) -> list[dict[str, Any]]:
    table = ddb.Table(TABLE)
    items: list[dict[str, Any]] = []
    for key in (
        {"userId": identity_id},
        {"userEmail": EMAIL},
        {"userId": identity_id, "userEmail": EMAIL},
    ):
        try:
            resp = table.get_item(Key=key)
        except ClientError as e:
            log(f"get_item {list(key)} {e.response.get('Error', {}).get('Code', '')}")
            continue
        item = resp.get("Item")
        if item:
            items.append(flatten(item))
            log(f"get_item hit keys={','.join(sorted(items[-1]))}")
    try:
        scanned = table.scan(Limit=25)
        for raw in scanned.get("Items", []):
            items.append(flatten(raw))
        log(f"scan returned {len(scanned.get('Items', []))} items")
    except ClientError as e:
        log(f"scan skipped {e.response.get('Error', {}).get('Code', '')}")
    return items


def cycle() -> dict[str, Any]:
    sec = secrets()
    identity_id, session = login(sec["password"])
    ddb = session.resource("dynamodb", region_name=COGNITO_REGION)
    items = fetch_items(ddb, identity_id)
    posted = 0
    for item in items:
        log(f"item keys={','.join(sorted(item))} sensor={item.get('sensorMake')}")
        entry = to_entry(item)
        if entry:
            post_entries(sec["ns_secret"], [entry])
            posted += 1
    if not posted:
        log("no glucose fields (heartbeat-only LibVal is expected until looper row is readable)")
    return {"identity": identity_id, "items": len(items), "posted": posted}


def handler(event, context):
    try:
        result = cycle()
        return {"ok": True, **result}
    except Exception as e:
        log(f"cycle error {type(e).__name__}: {e}")
        traceback.print_exc()
        raise
