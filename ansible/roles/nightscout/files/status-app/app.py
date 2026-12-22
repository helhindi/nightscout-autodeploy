#!/usr/bin/env python3
"""Personal consumables tracker at /status.

Reads and writes Nightscout treatments. API_SECRET stays on the server.
"""
from __future__ import annotations

import hashlib
import os
import re
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import requests
from flask import Flask, jsonify, request, send_from_directory

NS = os.environ.get("NIGHTSCOUT_URL", "http://nightscout:1337").rstrip("/")
SECRET = os.environ.get("API_SECRET", "")
TZ = ZoneInfo(os.environ.get("STATUS_TZ", "Europe/London"))
STATIC = os.path.join(os.path.dirname(__file__), "static")

KINDS = {
    "cannula": {
        "eventType": "Site Change",
        "label": "Cannula",
        "lifetime_hours": 72,
        "warn_hours": 44,
        "critical_hours": 68,
        "unit_label": "hours",
    },
    "sensor": {
        "eventType": "Sensor Change",
        "alt_event": "Sensor Start",
        "label": "Sensor",
        "lifetime_hours": 360,
        "warn_hours": 216,
        "critical_hours": 312,
        "unit_label": "hours",
    },
    "cartridge": {
        "eventType": "Insulin Change",
        "label": "Cartridge",
        "lifetime_hours": 168,
        "warn_hours": 144,
        "critical_hours": 168,
        "unit_label": "hours",
    },
    "battery": {
        "eventType": "Pump Battery Change",
        "label": "Pump battery",
        "lifetime_hours": 720,
        "warn_hours": 144,
        "critical_hours": 720,
        "unit_label": "hours",
    },
}

# Stored in the treatment's "reason", as on Nightscout's /pumpcalendar page.
FILLS = {"new": "New cartridge", "refill": "Refill"}

app = Flask(__name__, static_folder=STATIC, static_url_path="/status/static")


def ns_headers() -> dict[str, str]:
    digest = hashlib.sha1(SECRET.encode("utf-8")).hexdigest() if SECRET else ""
    return {
        "api-secret": digest,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def parse_when(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        if raw.endswith("Z"):
            return datetime.fromisoformat(raw.replace("Z", "+00:00"))
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
        return dt
    except ValueError:
        return None


def latest_for(kind: str) -> dict | None:
    spec = KINDS[kind]
    types = [spec["eventType"]]
    if spec.get("alt_event"):
        types.append(spec["alt_event"])
    best = None
    best_dt = None
    for event in types:
        r = requests.get(
            f"{NS}/api/v1/treatments.json",
            params={
                "find[eventType]": event,
                "find[created_at][$gte]": "1970-01-01T00:00:00.000Z",
                "count": 5,
            },
            headers=ns_headers(),
            timeout=20,
        )
        r.raise_for_status()
        for row in r.json() or []:
            dt = parse_when(row.get("created_at") or row.get("timestamp"))
            if not dt:
                continue
            if best_dt is None or dt > best_dt:
                best, best_dt = row, dt
    return best


def cartridge_rows(extra: dict | None = None) -> list[dict]:
    """Cartridge changes, oldest first."""
    r = requests.get(
        f"{NS}/api/v1/treatments.json",
        params={
            "find[eventType]": KINDS["cartridge"]["eventType"],
            "find[created_at][$gte]": "1970-01-01T00:00:00.000Z",
            "count": 1000,
        },
        headers=ns_headers(),
        timeout=20,
    )
    r.raise_for_status()
    rows = [row for row in (r.json() or []) if parse_when(row.get("created_at"))]
    if extra:
        rows.append(extra)
    return sorted(rows, key=lambda row: parse_when(row["created_at"]))


def cartridge_of(rows: list[dict], row: dict) -> list[dict]:
    """Every fill of the cartridge that `row` belongs to. Only a refill continues one."""
    first = last = next(i for i, other in enumerate(rows) if other is row)
    while first > 0 and rows[first].get("reason") == FILLS["refill"]:
        first -= 1
    while last + 1 < len(rows) and rows[last + 1].get("reason") == FILLS["refill"]:
        last += 1
    return rows[first : last + 1]


def refill_problem(when: datetime) -> str | None:
    """A cartridge takes one refill, within 7 days of going in."""
    added = {"created_at": when.isoformat(), "reason": FILLS["refill"]}
    fills = cartridge_of(cartridge_rows(added), added)
    if sum(row.get("reason") == FILLS["refill"] for row in fills) > 1:
        return "This cartridge has already been refilled once. Fit a new cartridge."
    age = when - parse_when(fills[0]["created_at"])
    if age.total_seconds() >= KINDS["cartridge"]["lifetime_hours"] * 3600:
        return "This cartridge is more than 7 days old. Fit a new cartridge."
    return None


def current_cartridge() -> dict:
    """Green while new, amber once refilled, red 7 days after it went in."""
    now = datetime.now(timezone.utc)
    rows = [row for row in cartridge_rows() if parse_when(row["created_at"]) <= now]
    if not rows:
        return {}
    fills = cartridge_of(rows, rows[-1])
    started = parse_when(fills[0]["created_at"])
    info = remaining("cartridge", started)
    fill = {v: k for k, v in FILLS.items()}.get(rows[-1].get("reason"), "unknown")
    if info["left_hours"] <= 0:
        info["state"] = "overdue"
    else:
        info["state"] = "warn" if fill == "refill" else "ok"
    return {**info, "fill": fill, "start_known": fills[0].get("reason") != FILLS["refill"]}


def parse_percent(notes: str | None, explicit: Any = None) -> float | None:
    if explicit not in (None, ""):
        try:
            return max(0.0, min(100.0, float(explicit)))
        except (TypeError, ValueError):
            pass
    if not notes:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*%", notes)
    if not m:
        return None
    return max(0.0, min(100.0, float(m.group(1))))


def remaining(kind: str, changed: datetime | None, notes: str = "", percent: float | None = None) -> dict:
    spec = KINDS[kind]
    life = spec["lifetime_hours"] * 3600
    if not changed:
        return {
            "changed_at": None,
            "age_hours": None,
            "left_hours": None,
            "pct": None,
            "charge_pct": None,
            "state": "unknown",
        }
    now = datetime.now(timezone.utc)
    age = (now - changed.astimezone(timezone.utc)).total_seconds()
    age_h = age / 3600
    left = life - age
    pct = max(0, min(100, (left / life) * 100))
    charge = parse_percent(notes, percent)
    if kind == "battery":
        level = charge if charge is not None else pct
        if level <= 20:
            state = "overdue"
        elif level <= 70:
            state = "warn"
        else:
            state = "ok"
    elif kind == "cannula":
        # Amber with 24h left; red when 3 days (72h) is reached.
        if age_h >= 72 or left <= 0:
            state = "overdue"
        elif left <= 24:
            state = "warn"
        else:
            state = "ok"
    else:
        warn_h = spec.get("warn_hours", life * 0.7 / 3600)
        crit_h = spec.get("critical_hours", spec["lifetime_hours"])
        if left <= 0 or age_h >= crit_h:
            state = "overdue"
        elif age_h >= warn_h:
            state = "warn"
        else:
            state = "ok"
    return {
        "changed_at": changed.astimezone(TZ).isoformat(),
        "age_hours": round(age_h, 2),
        "left_hours": round(left / 3600, 2),
        "pct": round(pct, 1),
        "charge_pct": charge,
        "state": state,
    }


@app.get("/status")
@app.get("/status/")
def index():
    return send_from_directory(STATIC, "index.html")


@app.get("/status/api/consumables")
def get_consumables():
    out = {}
    for kind, spec in KINDS.items():
        row = latest_for(kind)
        notes = (row or {}).get("notes") or ""
        changed = parse_when((row or {}).get("created_at"))
        info = remaining(kind, changed, notes=notes)
        if kind == "cartridge" and changed:
            info = current_cartridge() or info
        out[kind] = {
            **spec,
            **info,
            "notes": notes,
            # "insulin" is where entries made before cartridgeUnits kept it.
            "units": (row or {}).get("cartridgeUnits") or (row or {}).get("insulin"),
            "enteredBy": (row or {}).get("enteredBy") or "",
        }
    return jsonify(out)


@app.post("/status/api/consumables/<kind>")
def reset_consumable(kind: str):
    if kind not in KINDS:
        return jsonify({"error": "unknown kind"}), 400
    body = request.get_json(silent=True) or {}
    when = parse_when(body.get("changed_at")) or datetime.now(TZ)
    notes = (body.get("notes") or "").strip()
    payload = {
        "eventType": KINDS[kind]["eventType"],
        "created_at": when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "enteredBy": "status",
        "notes": notes,
    }
    if kind == "cartridge":
        if body.get("fill") not in FILLS:
            return jsonify({"error": "Choose new cartridge or refill"}), 400
        problem = refill_problem(when) if body["fill"] == "refill" else None
        if problem:
            return jsonify({"error": problem}), 400
        payload["reason"] = FILLS[body["fill"]]
    if kind == "cartridge" and body.get("units") not in (None, ""):
        try:
            units = float(body["units"])
        except (TypeError, ValueError):
            return jsonify({"error": "units must be a number"}), 400
        # Never "insulin": Nightscout counts that as a delivered dose (IOB, reports).
        payload["cartridgeUnits"] = units
        payload["notes"] = f"{units:g}U {notes}".strip()
    if kind == "battery" and body.get("percent") not in (None, ""):
        try:
            pct = max(0.0, min(100.0, float(body["percent"])))
        except (TypeError, ValueError):
            return jsonify({"error": "percent must be a number"}), 400
        extra = f"{pct:g}%"
        payload["notes"] = f"{extra} {notes}".strip() if notes else extra
    r = requests.post(
        f"{NS}/api/v1/treatments.json",
        headers=ns_headers(),
        json=payload,
        timeout=20,
    )
    if r.status_code >= 300:
        return jsonify({"error": r.text[:400], "status": r.status_code}), 502
    return jsonify({"ok": True, "eventType": payload["eventType"], "created_at": payload["created_at"]})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080)
