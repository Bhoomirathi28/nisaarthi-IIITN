"""Trips on the server: the part of SOS that does not depend on the worker's SIM card or phone.

1. The app starts a trip here (destination, reach-by time). Contacts are copied from the account.
2. During the trip the phone checks in every 2 minutes with its location (over Wi-Fi or mobile data;
   points taken offline are sent later with their own times).
3. The watchdog (run_watchdog, every minute) alerts the contacts by SMS from the server when
   - the phone goes silent: no check-in for SILENCE_MIN minutes (only for trips whose phone checks in
     in the background, i.e. the Android app; a closed browser tab is not a missing worker), or
   - the worker is late: not arrived REACH_GRACE_MIN minutes after the reach-by time.
4. An SOS can also come in over the internet (POST /sos), for a phone with no SIM or no signal.
   The server texts the contacts, whatever happened to the phone's own SMS.
5. If the SIM card is taken out during a trip (the Android service reports SIM "ready" then
   "absent"), the contacts are texted at once, and the silence alert drops to SIM_SILENCE_MIN.
6. Every alert carries a private link (/t/<code>) to the last known location, which works for
   PAGE_KEEP_H hours after the trip. Check-ins are deleted CHECKIN_KEEP_DAYS days after the trip ends.
"""
import json
import math
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from . import alerts

IST = timezone(timedelta(hours=5, minutes=30))

CHECKIN_EVERY_S = 120
SILENCE_MIN = 10
SIM_SILENCE_MIN = 4      # after the SIM was pulled out, a silent phone is alerted sooner
REACH_GRACE_MIN = 15
ARRIVED_M = 150
MAX_TRIP_H = 8           # a trip nobody ended stops being watched this long after its reach-by time (or start)
SOS_DEDUPE_S = 120       # the phone and the app may both send the same SOS; text contacts once
PAGE_KEEP_H = 24
CHECKIN_KEEP_DAYS = 7
MAX_POINTS = 100
TRAIL_H = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS trips (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  public_token TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL,              -- trip | sos (an SOS with no trip running)
  status TEXT NOT NULL,            -- active | ended
  background INTEGER NOT NULL,     -- 1: the phone checks in with the app closed (Android service)
  dest_lat REAL, dest_lon REAL, dest_name TEXT,
  reach_by TEXT,
  started_at TEXT NOT NULL,
  ended_at TEXT, end_reason TEXT,
  last_heard_at TEXT,              -- when the server last heard from the phone
  last_at TEXT, last_lat REAL, last_lon REAL, last_accuracy REAL, last_battery INTEGER, last_sim TEXT,
  silent_alert_at TEXT, late_alert_at TEXT, sos_at TEXT, sos_count INTEGER NOT NULL DEFAULT 0,
  sim_alert_at TEXT,
  contacts_json TEXT NOT NULL,
  link_base TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS trips_active ON trips(status);
CREATE INDEX IF NOT EXISTS trips_user ON trips(user_id, status);
CREATE TABLE IF NOT EXISTS checkins (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  trip_id TEXT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
  at TEXT NOT NULL,
  lat REAL NOT NULL, lon REAL NOT NULL,
  accuracy REAL, battery INTEGER, sim TEXT, net TEXT,
  received_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS checkins_trip ON checkins(trip_id, at);
CREATE TABLE IF NOT EXISTS beacons (
  user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  code TEXT NOT NULL UNIQUE,       -- 16 hex characters, broadcast over Bluetooth only during an SOS
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS relays (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  relayer_id TEXT NOT NULL,
  code TEXT NOT NULL,
  at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS relays_by ON relays(relayer_id, at);
CREATE TABLE IF NOT EXISTS contact_notices (
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  phone TEXT NOT NULL,
  sent_at TEXT NOT NULL,
  PRIMARY KEY (user_id, phone)
);
"""


class NotFound(LookupError):
    pass


class InvalidInput(ValueError):
    pass


def init(conn):
    conn.executescript(SCHEMA + alerts.SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(trips)")}
    if "sim_alert_at" not in cols:  # databases made before the SIM alert
        conn.execute("ALTER TABLE trips ADD COLUMN sim_alert_at TEXT")


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat() if dt else None


def _dt(s):
    return datetime.fromisoformat(s) if s else None


def _hhmm(dt):
    return dt.astimezone(IST).strftime("%H:%M") if dt else "?"


def metres(a_lat, a_lon, b_lat, b_lon):
    r = math.pi / 180
    h = (math.sin((b_lat - a_lat) * r / 2) ** 2
         + math.cos(a_lat * r) * math.cos(b_lat * r) * math.sin((b_lon - a_lon) * r / 2) ** 2)
    return 2 * 6371000 * math.asin(math.sqrt(h))


def _first_name(name):
    return (name or "").strip().split(" ")[0] or "Your contact"


def link(trip):
    return f"{trip['link_base'].rstrip('/')}/t/{trip['public_token']}"


def _row(conn, trip_id):
    row = conn.execute("SELECT t.*, u.name AS user_name FROM trips t JOIN users u ON u.id = t.user_id "
                       "WHERE t.id = ?", (trip_id,)).fetchone()
    return dict(row) if row else None


def own_trip(conn, user_id, trip_id):
    t = _row(conn, trip_id)
    if not t or t["user_id"] != user_id:
        raise NotFound("trip")
    return t


def active_trip(conn, user_id):
    row = conn.execute("SELECT id FROM trips WHERE user_id = ? AND status = 'active' "
                       "ORDER BY started_at DESC LIMIT 1", (user_id,)).fetchone()
    return _row(conn, row["id"]) if row else None


def summary(trip):
    """What the app gets back about its own trip."""
    return {"id": trip["id"], "kind": trip["kind"], "status": trip["status"], "link": link(trip),
            "reach_by": trip["reach_by"], "background": bool(trip["background"]),
            "checkin_every_s": CHECKIN_EVERY_S, "silence_minutes": SILENCE_MIN if trip["background"] else None,
            "late_after_minutes": REACH_GRACE_MIN if trip["reach_by"] else None,
            "end_reason": trip["end_reason"]}


def _text(conn, trip, kind, body):
    phones = [c["phone"] for c in json.loads(trip["contacts_json"])]
    return alerts.send(conn, phones, body, kind, trip_id=trip["id"], user_id=trip["user_id"])


def _was_alerted(trip):
    return bool(trip["silent_alert_at"] or trip["late_alert_at"] or trip["sos_at"] or trip["sim_alert_at"])


# ---- Bluetooth SOS: a phone with no SIM and no internet broadcasts its code; a nearby
#      NISAARTHI phone with internet relays it here ----

RELAY_WINDOW_MIN = 30     # one SMS per Bluetooth SOS; relays after that only update the location
RELAY_PER_HOUR = 60       # per relaying phone, against abuse
RELAY_ACCURACY_M = 50     # a relayer's own position is within Bluetooth range of the person


def beacon_code(conn, user_id, now=None):
    """The account's beacon code (made once). The phone keeps it, so it works with no internet later."""
    row = conn.execute("SELECT code FROM beacons WHERE user_id = ?", (user_id,)).fetchone()
    if row:
        return row["code"]
    code = secrets.token_hex(8)
    conn.execute("INSERT INTO beacons (user_id, code, created_at) VALUES (?,?,?)",
                 (user_id, code, _iso(now or datetime.now(timezone.utc))))
    conn.commit()
    return code


def relay(conn, relayer, *, code, lat=None, lon=None, relay_lat=None, relay_lon=None, link_base="", now=None):
    """A nearby phone heard a Bluetooth SOS. Returns only {"accepted": bool}: the relayer never learns
    whose SOS it was."""
    now = now or datetime.now(timezone.utc)
    code = (code or "").lower()
    since = _iso(now - timedelta(hours=1))
    n = conn.execute("SELECT COUNT(*) FROM relays WHERE relayer_id = ? AND at >= ?", (relayer["id"], since)).fetchone()[0]
    if n >= RELAY_PER_HOUR:
        raise InvalidInput("relay_limit")
    conn.execute("INSERT INTO relays (relayer_id, code, at) VALUES (?,?,?)", (relayer["id"], code, _iso(now)))
    conn.commit()
    row = conn.execute("SELECT user_id FROM beacons WHERE code = ?", (code,)).fetchone()
    if not row or row["user_id"] == relayer["id"]:
        return {"accepted": False}
    owner = conn.execute("SELECT * FROM users WHERE id = ?", (row["user_id"],)).fetchone()
    from .users import _user_dict  # avoids a circular import at load time
    user = _user_dict(conn, owner)
    if not user["contacts"]:
        return {"accepted": False}
    # Where: the position in the beacon if it had one, else the relaying phone's (within Bluetooth range)
    if lat is not None and lon is not None:
        point = {"lat": lat, "lon": lon, "accuracy": None}
    elif relay_lat is not None and relay_lon is not None:
        point = {"lat": relay_lat, "lon": relay_lon, "accuracy": RELAY_ACCURACY_M}
    else:
        point = None
    trip = active_trip(conn, user["id"])
    recent = trip and trip["sos_at"] and now - _dt(trip["sos_at"]) < timedelta(minutes=RELAY_WINDOW_MIN)
    if recent:  # contacts already know: just keep the location fresh
        if point:
            add_checkins(conn, trip, [{**point, "at": now}], now, check_arrival=False)
        return {"accepted": True}
    sos(conn, user, trip_id=trip["id"] if trip else None, source="bluetooth", link_base=link_base, now=now,
        **({"lat": point["lat"], "lon": point["lon"], "accuracy": point["accuracy"]} if point else {}))
    return {"accepted": True}


# ---- Contacts are told once that they were added ----

def notify_new_contacts(conn, user, now=None):
    """One SMS to each contact the first time they are added, so an alert later is not a surprise
    (and not mistaken for spam). Returns how many were told."""
    now = now or datetime.now(timezone.utc)
    told = {r["phone"] for r in conn.execute("SELECT phone FROM contact_notices WHERE user_id = ?", (user["id"],))}
    new = [c["phone"] for c in user["contacts"] if c["phone"] not in told]
    if not new:
        return 0
    name = _first_name(user["name"])
    alerts.send(conn, new, f"NISAARTHI: {name} added you as an emergency contact for late-night trips home. "
                           f"You will get an SMS with {name}'s location only if they need help.",
                "contact_added", user_id=user["id"])
    conn.executemany("INSERT OR IGNORE INTO contact_notices (user_id, phone, sent_at) VALUES (?,?,?)",
                     [(user["id"], p, _iso(now)) for p in new])
    conn.commit()
    return len(new)


# ---- Start, check in, end ----

def start_trip(conn, user, *, dest=None, dest_name=None, reach_by=None, background=False,
               link_base="", now=None, kind="trip"):
    now = now or datetime.now(timezone.utc)
    if not user["contacts"]:
        raise InvalidInput("contacts_required")
    if dest is not None and not (-90 <= dest[0] <= 90 and -180 <= dest[1] <= 180):
        raise InvalidInput("destination")
    # One trip at a time: a new search replaces the old trip
    old = active_trip(conn, user["id"])
    if old:
        end_trip(conn, old, "replaced", now)
    trip_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO trips (id, user_id, public_token, kind, status, background, dest_lat, dest_lon, dest_name, "
        "reach_by, started_at, last_heard_at, contacts_json, link_base) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (trip_id, user["id"], secrets.token_urlsafe(18), kind, "active", int(bool(background)),
         dest[0] if dest else None, dest[1] if dest else None, (dest_name or "")[:80] or None,
         _iso(reach_by), _iso(now), _iso(now),
         json.dumps([{"name": c["name"], "phone": c["phone"]} for c in user["contacts"]]), link_base))
    conn.commit()
    return _row(conn, trip_id)


def add_checkins(conn, trip, points, now=None, check_arrival=True, background=False, sim=None):
    """points: [{at, lat, lon, accuracy?, battery?, sim?, net?}]. sim: the phone's SIM state now
    ("ready", "absent", "other"), sent even with no location. Returns the trip's state for the app."""
    now = now or datetime.now(timezone.utc)
    if trip["status"] != "active":
        return {"status": trip["status"], "end_reason": trip["end_reason"], "arrived": trip["end_reason"] == "arrived"}
    points = points[-MAX_POINTS:]
    started = _dt(trip["started_at"])
    rows = []
    for p in points:
        at = p.get("at") or now
        at = min(max(at, started - timedelta(minutes=5)), now)  # a phone clock can be wrong
        if not (-90 <= p["lat"] <= 90 and -180 <= p["lon"] <= 180):
            continue
        rows.append((trip["id"], _iso(at), p["lat"], p["lon"], p.get("accuracy"), p.get("battery"),
                     p.get("sim"), p.get("net"), _iso(now)))
    conn.executemany("INSERT INTO checkins (trip_id, at, lat, lon, accuracy, battery, sim, net, received_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?)", rows)
    conn.execute("UPDATE trips SET last_heard_at = ? WHERE id = ?", (_iso(now), trip["id"]))
    if background and not trip["background"]:
        conn.execute("UPDATE trips SET background = 1 WHERE id = ?", (trip["id"],))
    latest = max(rows, key=lambda r: r[1]) if rows else None
    if latest and (not trip["last_at"] or latest[1] >= trip["last_at"]):
        conn.execute("UPDATE trips SET last_at=?, last_lat=?, last_lon=?, last_accuracy=?, last_battery=? "
                     "WHERE id = ?", (latest[1], latest[2], latest[3], latest[4], latest[5], trip["id"]))
    new_sim = sim or (latest[6] if latest else None)
    if new_sim:
        conn.execute("UPDATE trips SET last_sim = ? WHERE id = ?", (new_sim, trip["id"]))
    conn.commit()
    sim_pulled = trip["last_sim"] == "ready" and new_sim == "absent"
    trip = _row(conn, trip["id"])

    # The SIM was taken out mid-trip (a thief's first move): tell the contacts straight away.
    # A phone that started the trip with no SIM never alerts.
    if sim_pulled and trip["kind"] == "trip" and _claim(conn, trip["id"], "sim_alert_at", now):
        trip = _row(conn, trip["id"])
        name = _first_name(trip["user_name"])
        where = (f"Last location ({_hhmm(_dt(trip['last_at']))})" if trip["last_lat"] is not None
                 else "Location not known yet")
        _text(conn, trip, "sim_removed",
              f"NISAARTHI ALERT: The SIM card was removed from {name}'s phone at {_hhmm(now)} on the way home. "
              f"Calls to {name} may not connect. {where}: {link(trip)} Please check on them.")

    # The phone was reported silent and is back: tell the contacts, and watch for silence again
    if trip["silent_alert_at"]:
        conn.execute("UPDATE trips SET silent_alert_at = NULL WHERE id = ?", (trip["id"],))
        conn.commit()
        _text(conn, trip, "back_online",
              f"NISAARTHI: {_first_name(trip['user_name'])}'s phone is back online ({_hhmm(now)}). "
              f"Live location: {link(trip)}")
        trip = _row(conn, trip["id"])

    if (check_arrival and trip["kind"] == "trip" and trip["dest_lat"] is not None and trip["last_lat"] is not None
            and metres(trip["last_lat"], trip["last_lon"], trip["dest_lat"], trip["dest_lon"]) <= ARRIVED_M):
        end_trip(conn, trip, "arrived", now)
        return {"status": "ended", "end_reason": "arrived", "arrived": True}
    return {"status": "active", "arrived": False, "next_in_s": CHECKIN_EVERY_S}


def end_trip(conn, trip, reason, now=None):
    """reason: user (Finish trip / I'm safe), arrived, replaced, expired."""
    now = now or datetime.now(timezone.utc)
    cur = conn.execute("UPDATE trips SET status = 'ended', ended_at = ?, end_reason = ? "
                       "WHERE id = ? AND status = 'active'", (_iso(now), reason, trip["id"]))
    conn.commit()
    if cur.rowcount and _was_alerted(trip) and reason in ("user", "arrived"):
        name = _first_name(trip["user_name"])
        body = (f"NISAARTHI: {name} reached home safely at {_hhmm(now)}." if reason == "arrived"
                else f"NISAARTHI: {name} says they are safe now ({_hhmm(now)}). Thank you.")
        _text(conn, trip, "safe", body)
    return _row(conn, trip["id"])


# ---- SOS over the internet ----

def sos(conn, user, *, trip_id=None, lat=None, lon=None, accuracy=None, at=None, battery=None,
        source="app", background=False, link_base="", now=None):
    """Texts every contact from the server with a live-location link. Works for a phone with no SIM:
    it only needs Wi-Fi or mobile data for this one request."""
    now = now or datetime.now(timezone.utc)
    trip = None
    if trip_id:
        t = _row(conn, trip_id)
        if t and t["user_id"] == user["id"] and t["status"] == "active":
            trip = t
    trip = trip or active_trip(conn, user["id"])
    if not trip:  # SOS with no trip running: open one so the location link exists and check-ins can follow
        trip = start_trip(conn, user, background=background, link_base=link_base, now=now, kind="sos")
    if lat is not None and lon is not None:
        add_checkins(conn, trip, [{"at": at or now, "lat": lat, "lon": lon, "accuracy": accuracy,
                                   "battery": battery}], now, check_arrival=False)  # an SOS near home is still an SOS
        trip = _row(conn, trip["id"])

    last = _dt(trip["sos_at"])
    if last and (now - last).total_seconds() < SOS_DEDUPE_S:
        return {"trip": summary(trip), "deduped": True, "sent": 0, "failed": 0}
    conn.execute("UPDATE trips SET sos_at = ?, sos_count = sos_count + 1 WHERE id = ?", (_iso(now), trip["id"]))
    conn.commit()
    trip = _row(conn, trip["id"])
    where = f"Live location: {link(trip)}" if trip["last_lat"] is not None else f"Location not known yet: {link(trip)}"
    via = " Their phone has no signal; a nearby phone passed this on over Bluetooth." if source == "bluetooth" else ""
    res = _text(conn, trip, "sos", f"NISAARTHI SOS: {_first_name(trip['user_name'])} needs help ({_hhmm(now)}).{via} "
                                   f"{where} Call them now, or call 112.")
    return {"trip": summary(trip), "deduped": False, **res}


# ---- Watchdog: the dead-man switch ----

def _claim(conn, trip_id, column, now):
    """Marks an alert as sent only once, even if two watchdogs run at the same time."""
    cur = conn.execute(f"UPDATE trips SET {column} = ? WHERE id = ? AND status = 'active' AND {column} IS NULL",
                       (_iso(now), trip_id))
    conn.commit()
    return cur.rowcount == 1


def run_watchdog(conn, now=None):
    """Run every minute. Returns what it did, for logs and tests."""
    now = now or datetime.now(timezone.utc)
    done = {"silent": [], "late": [], "expired": [], "purged": 0}
    for (trip_id,) in conn.execute("SELECT id FROM trips WHERE status = 'active'").fetchall():
        t = _row(conn, trip_id)
        name = _first_name(t["user_name"])
        reach_by = _dt(t["reach_by"])
        base = reach_by or _dt(t["started_at"])
        if now > base + timedelta(hours=MAX_TRIP_H):
            end_trip(conn, t, "expired", now)
            done["expired"].append(trip_id)
            continue
        seen = _dt(t["last_at"])
        seen_txt = f"Last location ({_hhmm(seen)})" if t["last_lat"] is not None else "Location not known"

        heard = _dt(t["last_heard_at"]) or _dt(t["started_at"])
        silence = SIM_SILENCE_MIN if t["sim_alert_at"] else SILENCE_MIN
        if (t["kind"] == "trip" and t["background"] and now - heard > timedelta(minutes=silence)
                and _claim(conn, trip_id, "silent_alert_at", now)):
            _text(conn, t, "silent",
                  f"NISAARTHI ALERT: {name}'s phone stopped responding at {_hhmm(heard)} on the way home. "
                  f"{seen_txt}: {link(t)} Please call them.")
            done["silent"].append(trip_id)

        if (t["kind"] == "trip" and reach_by and now > reach_by + timedelta(minutes=REACH_GRACE_MIN)
                and _claim(conn, trip_id, "late_alert_at", now)):
            _text(conn, t, "late",
                  f"NISAARTHI ALERT: {name} has not reached home (due {_hhmm(reach_by)}). "
                  f"{seen_txt}: {link(t)} Please call them.")
            done["late"].append(trip_id)

    # Privacy: locations are kept for a week after a trip, then deleted
    cutoff = _iso(now - timedelta(days=CHECKIN_KEEP_DAYS))
    old = [r[0] for r in conn.execute("SELECT id FROM trips WHERE status = 'ended' AND ended_at < ? "
                                      "AND last_lat IS NOT NULL", (cutoff,)).fetchall()]
    for trip_id in old:
        done["purged"] += conn.execute("DELETE FROM checkins WHERE trip_id = ?", (trip_id,)).rowcount
        conn.execute("UPDATE trips SET last_lat=NULL, last_lon=NULL, last_accuracy=NULL, dest_lat=NULL, "
                     "dest_lon=NULL, dest_name=NULL WHERE id = ?", (trip_id,))
    conn.commit()
    return done


# ---- The contacts' page ----

def public_view(conn, public_token, now=None):
    """What a contact sees at /t/<code>. None if the code is unknown."""
    now = now or datetime.now(timezone.utc)
    row = conn.execute("SELECT id FROM trips WHERE public_token = ?", (public_token,)).fetchone()
    if not row:
        return None
    t = _row(conn, row["id"])
    out = {"name": _first_name(t["user_name"]), "kind": t["kind"], "reach_by": t["reach_by"],
           "started_at": t["started_at"], "ended_at": t["ended_at"], "end_reason": t["end_reason"],
           "now": _iso(now), "checkin_every_s": CHECKIN_EVERY_S}
    ended = _dt(t["ended_at"])
    if t["status"] == "ended" and now - ended > timedelta(hours=PAGE_KEEP_H):
        return {**out, "state": "expired"}
    if t["status"] == "ended" and (t["end_reason"] in ("arrived", "user") or not _was_alerted(t)):
        # A trip that ended well shows no location
        return {**out, "state": "arrived" if t["end_reason"] == "arrived" else "ended"}
    if t["sos_at"]:
        state = "sos"
    elif t["silent_alert_at"]:
        state = "silent"
    elif t["sim_alert_at"]:
        state = "sim_removed"
    elif t["late_alert_at"]:
        state = "late"
    else:
        state = "active" if t["status"] == "active" else "ended"
    since = _iso(max(now - timedelta(hours=TRAIL_H), _dt(t["started_at"])))
    trail = conn.execute("SELECT lat, lon FROM checkins WHERE trip_id = ? AND at >= ? ORDER BY at LIMIT 300",
                         (t["id"], since)).fetchall()
    out.update({
        "state": state,
        "last": ({"lat": t["last_lat"], "lon": t["last_lon"], "at": t["last_at"], "accuracy": t["last_accuracy"],
                  "battery": t["last_battery"]} if t["last_lat"] is not None else None),
        "last_heard_at": t["last_heard_at"],
        "destination": ({"lat": t["dest_lat"], "lon": t["dest_lon"], "name": t["dest_name"]}
                        if t["dest_lat"] is not None else None),
        "trail": [[r["lat"], r["lon"]] for r in trail],
        "sos_at": t["sos_at"],
    })
    return out
