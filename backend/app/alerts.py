"""Texts to emergency contacts sent by the server, so an alert still goes out when the worker's phone
has no SIM, no signal or is switched off.

Providers (SMS_PROVIDER in backend/.env):
  log       default. Nothing is sent; each message is only written to the alerts table and the server log.
  fast2sms  Fast2SMS bulkV2 API. FAST2SMS_ROUTE=q (Quick SMS, free text, no DLT needed) or
            dlt (needs FAST2SMS_SENDER_ID and an approved template in FAST2SMS_TEMPLATE_ID).
  twilio    Twilio Messages API (TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_FROM).

Every attempt is recorded in the alerts table, so a team member can see what went out and what failed.
"""
import logging
import os
from datetime import datetime, timezone

import httpx

log = logging.getLogger("nisaarthi.alerts")

SCHEMA = """
CREATE TABLE IF NOT EXISTS alerts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  trip_id TEXT,
  user_id TEXT,
  kind TEXT NOT NULL,
  phone TEXT NOT NULL,
  provider TEXT NOT NULL,
  status TEXT NOT NULL,
  error TEXT,
  body TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS alerts_trip ON alerts(trip_id);
"""

TIMEOUT = 10.0


def provider():
    return os.getenv("SMS_PROVIDER", "log").strip().lower() or "log"


def _digits10(phone):
    """+919876543210 -> 9876543210 (Fast2SMS wants 10-digit Indian numbers)."""
    d = "".join(ch for ch in phone if ch.isdigit())
    return d[-10:]


def _send_fast2sms(phones, body, variables=None):
    key = os.getenv("FAST2SMS_API_KEY", "").strip()
    if not key:
        raise RuntimeError("FAST2SMS_API_KEY not set")
    route = os.getenv("FAST2SMS_ROUTE", "q").strip() or "q"
    data = {"route": route, "numbers": ",".join(_digits10(p) for p in phones)}
    if route == "dlt":
        data["sender_id"] = os.getenv("FAST2SMS_SENDER_ID", "").strip()
        data["message"] = os.getenv("FAST2SMS_TEMPLATE_ID", "").strip()
        data["variables_values"] = "|".join(variables or [])
    else:
        data["message"] = body
    r = httpx.post("https://www.fast2sms.com/dev/bulkV2", json=data,
                   headers={"authorization": key, "cache-control": "no-cache"}, timeout=TIMEOUT)
    out = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code != 200 or not out.get("return"):
        raise RuntimeError(f"fast2sms {r.status_code}: {out.get('message') or r.text[:200]}")


def _send_twilio(phone, body):
    sid = os.getenv("TWILIO_ACCOUNT_SID", "").strip()
    token = os.getenv("TWILIO_AUTH_TOKEN", "").strip()
    sender = os.getenv("TWILIO_FROM", "").strip()
    if not (sid and token and sender):
        raise RuntimeError("TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN and TWILIO_FROM must be set")
    r = httpx.post(f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
                   data={"To": phone, "From": sender, "Body": body}, auth=(sid, token), timeout=TIMEOUT)
    if r.status_code >= 300:
        raise RuntimeError(f"twilio {r.status_code}: {r.text[:200]}")


def send(conn, phones, body, kind, trip_id=None, user_id=None, variables=None):
    """Text body to every phone. Returns {"sent": n, "failed": n, "provider": name}. Never raises."""
    phones = [p for p in dict.fromkeys(phones) if p]
    name = provider()
    results = {}
    if name == "fast2sms":
        try:
            _send_fast2sms(phones, body, variables)
            results = {p: None for p in phones}
        except Exception as e:  # one API call for all numbers
            results = {p: str(e) for p in phones}
    else:
        for p in phones:
            try:
                if name == "twilio":
                    _send_twilio(p, body)
                elif name != "log":
                    raise RuntimeError(f"unknown SMS_PROVIDER {name}")
                results[p] = None
            except Exception as e:
                results[p] = str(e)
    now = datetime.now(timezone.utc).isoformat()
    for p, err in results.items():
        status = "failed" if err else ("logged" if name == "log" else "sent")
        conn.execute("INSERT INTO alerts (trip_id, user_id, kind, phone, provider, status, error, body, created_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?)", (trip_id, user_id, kind, p, name, status, err, body, now))
        if err:
            log.warning("SMS to %s failed (%s): %s", p[-4:], kind, err)
        else:
            log.info("SMS %s to ...%s via %s: %s", kind, p[-4:], name, body)
    conn.commit()
    failed = sum(1 for e in results.values() if e)
    return {"sent": len(results) - failed, "failed": failed, "provider": name}
