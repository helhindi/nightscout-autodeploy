#!/usr/bin/env python3
"""CamAPS FX companion → Nightscout poller.

Logs in with Cognito SRP, exchanges the IdToken for Cognito Identity
credentials, reads DynamoDB, and POSTs new CGM points to Nightscout.

Never logs tokens, passwords, or AWS keys.
"""
from __future__ import annotations

import json
import os
import sys
import time
import traceback
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import boto3
import requests
from botocore.exceptions import ClientError
from pycognito import Cognito

REGION = os.environ["CAMAPS_COGNITO_REGION"]
USER_POOL_ID = os.environ["CAMAPS_COGNITO_USER_POOL_ID"]
CLIENT_ID = os.environ["CAMAPS_COGNITO_CLIENT_ID"]
IDENTITY_POOL_ID = os.environ["CAMAPS_COGNITO_IDENTITY_POOL_ID"]
TABLE = os.environ.get("CAMAPS_DYNAMODB_TABLE", "LibVal")
EMAIL = os.environ["CAMAPS_COMPANION_EMAIL"]
PASSWORD = os.environ.get("CAMAPS_COMPANION_PASSWORD", "")
NS_ENDPOINT = os.environ["CONNECT_NIGHTSCOUT_ENDPOINT"].rstrip("/")
NS_SECRET = os.environ["CONNECT_API_SECRET"]
POLL_SECONDS = int(os.environ.get("CAMAPS_POLL_SECONDS", "60"))
DEVICE = os.environ.get("CAMAPS_NS_DEVICE", "camaps-companion")

IDP = f"cognito-idp.{REGION}.amazonaws.com/{USER_POOL_ID}"
GLUCOSE_KEYS = (
    "sgv",
    "glucose",
    "glucoseValue",
    "glucoseMmol",
    "glucoseMgdl",
    "bg",
    "bgValue",
    "reading",
    "cgm",
    "mmol",
    "mgdl",
    "value",
)
TIME_KEYS = (
    "date",
    "dateString",
    "timestamp",
    "time",
    "mills",
    "createdAt",
    "updatedAt",
    "eventTime",
    "readingTime",
)


def log(msg: str) -> None:
    print(msg, flush=True)


def die_if_no_password() -> None:
    if not PASSWORD:
        log("CAMAPS_COMPANION_PASSWORD is empty. Set camaps_companion_password in group_vars/all.yml and redeploy.")
        while True:
            time.sleep(300)


def unwrap(value: Any) -> Any:
    if isinstance(value, dict) and len(value) == 1:
        k, v = next(iter(value.items()))
        if k in ("S", "N", "BOOL", "NULL"):
            if k == "N":
                return float(v)
            if k == "BOOL":
                return bool(v)
            if k == "NULL":
                return None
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


def login() -> tuple[str, Any]:
    user = Cognito(USER_POOL_ID, CLIENT_ID, username=EMAIL, user_pool_region=REGION)
    user.authenticate(password=PASSWORD)
    if not user.id_token:
        raise RuntimeError("Cognito login returned no id_token")
    ident = boto3.client("cognito-identity", region_name=REGION)
    logins = {IDP: user.id_token}
    got = ident.get_id(IdentityPoolId=IDENTITY_POOL_ID, Logins=logins)
    identity_id = got["IdentityId"]
    creds = ident.get_credentials_for_identity(IdentityId=identity_id, Logins=logins)
    c = creds["Credentials"]
    session = boto3.Session(
        aws_access_key_id=c["AccessKeyId"],
        aws_secret_access_key=c["SecretKey"],
        aws_session_token=c["SessionToken"],
        region_name=REGION,
    )
    log(f"cognito ok identity={identity_id}")
    return identity_id, session


def item_keys(item: dict[str, Any]) -> str:
    return ",".join(sorted(item.keys()))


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
            # skip short TTLs that look like unix expiry ~now+minutes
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


def to_entry(flat: dict[str, Any], device: str) -> dict[str, Any] | None:
    sgv, gkey = extract_sgv(flat)
    if sgv is None:
        return None
    mills = extract_date_ms(flat) or int(time.time() * 1000)
    return {
        "type": "sgv",
        "sgv": sgv,
        "date": mills,
        "dateString": datetime.fromtimestamp(mills / 1000, tz=timezone.utc).isoformat(),
        "device": device,
        "direction": "NONE",
        "source": gkey,
    }


def post_entries(entries: list[dict[str, Any]]) -> None:
    if not entries:
        return
    r = requests.post(
        f"{NS_ENDPOINT}/api/v1/entries.json",
        headers={"api-secret": NS_SECRET, "Content-Type": "application/json"},
        data=json.dumps(entries),
        timeout=30,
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
            code = e.response.get("Error", {}).get("Code", "")
            log(f"get_item key={list(key)} {code}")
            continue
        item = resp.get("Item")
        if item:
            items.append(flatten(item))
            log(f"get_item hit keys={item_keys(items[-1])}")
    try:
        scanned = table.scan(Limit=25)
        for raw in scanned.get("Items", []):
            items.append(flatten(raw))
        log(f"scan returned {len(scanned.get('Items', []))} items")
    except ClientError as e:
        log(f"scan skipped {e.response.get('Error', {}).get('Code', '')}")
    try:
        client = ddb.meta.client
        tables = client.list_tables().get("TableNames", [])
        log(f"tables {tables}")
    except ClientError as e:
        log(f"list_tables skipped {e.response.get('Error', {}).get('Code', '')}")
    return items


def cycle(seen: set[str]) -> None:
    identity_id, session = login()
    ddb = session.resource("dynamodb", region_name=REGION)
    items = fetch_items(ddb, identity_id)
    if not items:
        log("no dynamodb items")
        return
    new_entries: list[dict[str, Any]] = []
    for item in items:
        log(f"item keys={item_keys(item)} email={item.get('userEmail')} sensor={item.get('sensorMake')}")
        entry = to_entry(item, DEVICE)
        if not entry:
            continue
        dedupe = f"{entry['date']}:{entry['sgv']}"
        if dedupe in seen:
            continue
        seen.add(dedupe)
        new_entries.append(entry)
    post_entries(new_entries)
    if not new_entries:
        log("no glucose fields in items (companion heartbeat only is expected until looper row is readable)")


def main() -> int:
    die_if_no_password()
    log(f"poller start pool={USER_POOL_ID} table={TABLE} interval={POLL_SECONDS}s")
    seen: set[str] = set()
    while True:
        try:
            cycle(seen)
        except Exception as e:
            log(f"cycle error {type(e).__name__}: {e}")
            traceback.print_exc()
        time.sleep(POLL_SECONDS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
