"""Community data: post-trip feedback, quick reports from workers, and Rider Eyes street readings.

Stored in the same SQLite file as users. Rider Eyes keeps only the scores of a frame; the image
itself is never written anywhere. Everything here is evidence from people, so it is labelled
PROBABLE at best (a fresh Rider Eyes reading counts as KNOWN for an hour, like other live data).
"""
from datetime import datetime, timedelta, timezone

from . import trips, users

IST = timezone(timedelta(hours=5, minutes=30))
REPORT_KINDS = {"place_closed", "place_open", "dark", "lit"}
MAX_REPORTS_PER_FEEDBACK = 20
MAX_REPORTS_PER_DAY = 60          # per user, so one phone cannot flood an area
MAX_FRAMES_PER_DAY = 2000         # Rider Eyes sends a frame every ~30 s during a shift
REPORT_WINDOW_DAYS = 30
OBS_WINDOW_DAYS = 30
NIGHT_START_H, NIGHT_END_H = 19, 6   # street light only means something after dark

SCHEMA = """
CREATE TABLE IF NOT EXISTS trip_feedback (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
  rating INTEGER,
  mode TEXT,
  comment TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reports (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
  feedback_id INTEGER REFERENCES trip_feedback(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,
  place_id TEXT,
  place_name TEXT,
  lat REAL NOT NULL,
  lon REAL NOT NULL,
  local_hour INTEGER NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reports_geo ON reports(lat, lon);
CREATE INDEX IF NOT EXISTS reports_place ON reports(place_id);
CREATE TABLE IF NOT EXISTS street_obs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
  lat REAL NOT NULL,
  lon REAL NOT NULL,
  lighting INTEGER NOT NULL,
  activity INTEGER,
  street INTEGER NOT NULL,
  verdict TEXT NOT NULL,
  infrared INTEGER NOT NULL DEFAULT 0,
  night INTEGER NOT NULL,
  captured_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS obs_geo ON street_obs(lat, lon);
"""


class InvalidInput(ValueError):
    pass


def connect(path=None):
    conn = users.connect(path)
    conn.executescript(SCHEMA)
    trips.init(conn)
    return conn


def _now():
    return datetime.now(timezone.utc)


def is_night(dt):
    h = dt.astimezone(IST).hour
    return h >= NIGHT_START_H or h < NIGHT_END_H


def _check_point(lat, lon):
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise InvalidInput("location")


def _count_today(conn, table, user_id, column="created_at"):
    if not user_id:
        return 0
    since = (_now() - timedelta(days=1)).isoformat()
    return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE user_id = ? AND {column} >= ?",
                        (user_id, since)).fetchone()[0]


def _clean_report(r):
    kind = r.get("kind")
    if kind not in REPORT_KINDS:
        raise InvalidInput("report_kind")
    _check_point(r.get("lat"), r.get("lon"))
    if kind in ("place_closed", "place_open") and not r.get("place_id"):
        raise InvalidInput("place_required")
    return {"kind": kind, "place_id": (r.get("place_id") or None), "place_name": (r.get("place_name") or "")[:80] or None,
            "lat": float(r["lat"]), "lon": float(r["lon"])}


def _insert_reports(conn, user_id, feedback_id, reports, at):
    hour = at.astimezone(IST).hour
    conn.executemany(
        "INSERT INTO reports (user_id, feedback_id, kind, place_id, place_name, lat, lon, local_hour, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(user_id, feedback_id, r["kind"], r["place_id"], r["place_name"], r["lat"], r["lon"], hour, at.isoformat())
         for r in reports])


def save_feedback(conn, user_id, rating=None, mode=None, comment=None, reports=(), at=None):
    """A worker's rating of a finished trip, with corrections about places and dark stretches."""
    at = at or _now()
    if rating is not None and not (1 <= int(rating) <= 5):
        raise InvalidInput("rating")
    reports = [_clean_report(r) for r in reports or []]
    if len(reports) > MAX_REPORTS_PER_FEEDBACK:
        raise InvalidInput("too_many_reports")
    if _count_today(conn, "reports", user_id) + len(reports) > MAX_REPORTS_PER_DAY:
        raise InvalidInput("daily_limit")
    with conn:
        cur = conn.execute("INSERT INTO trip_feedback (user_id, rating, mode, comment, created_at) VALUES (?, ?, ?, ?, ?)",
                           (user_id, rating, mode, (comment or "").strip()[:300] or None, at.isoformat()))
        _insert_reports(conn, user_id, cur.lastrowid, reports, at)
    return {"id": cur.lastrowid, "reports": len(reports)}


def save_report(conn, user_id, report, at=None):
    """One quick report sent during a trip ("this stretch is dark")."""
    at = at or _now()
    r = _clean_report(report)
    if _count_today(conn, "reports", user_id) + 1 > MAX_REPORTS_PER_DAY:
        raise InvalidInput("daily_limit")
    with conn:
        _insert_reports(conn, user_id, None, [r], at)
    return {"saved": 1}


def save_street_obs(conn, user_id, lat, lon, check, captured_at=None):
    """Store the scores of one Rider Eyes frame. The image is never stored."""
    _check_point(lat, lon)
    at = captured_at or _now()
    if at > _now() + timedelta(minutes=5) or at < _now() - timedelta(days=1):
        raise InvalidInput("captured_at")
    if _count_today(conn, "street_obs", user_id, "captured_at") >= MAX_FRAMES_PER_DAY:
        raise InvalidInput("daily_limit")
    night = is_night(at)
    with conn:
        conn.execute(
            "INSERT INTO street_obs (user_id, lat, lon, lighting, activity, street, verdict, infrared, night, captured_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, lat, lon, check["lighting_score"], check.get("activity_score"), check["street_score"],
             check["verdict"], int(bool(check.get("ir_mode"))), int(night), at.isoformat()))
    return {"night": night}


# ---- Reading community data for the planner and the map ----

def _box_rows(conn, table, box, since_col, days):
    s, w, n, e = box
    since = (_now() - timedelta(days=days)).isoformat()
    return conn.execute(f"SELECT * FROM {table} WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ? AND {since_col} >= ?",
                        (s, n, w, e, since)).fetchall()


def place_reports(conn, box):
    """{place_id: [{"kind", "hour", "at"}]} for place reports in the box."""
    out = {}
    for r in _box_rows(conn, "reports", box, "created_at", REPORT_WINDOW_DAYS):
        if r["place_id"] and r["kind"] in ("place_closed", "place_open"):
            out.setdefault(r["place_id"], []).append({"kind": r["kind"], "hour": r["local_hour"], "at": r["created_at"]})
    return out


def street_evidence(conn, box):
    """Night-time light evidence in the box: Rider Eyes readings and worker reports of dark or lit stretches."""
    out = []
    for o in _box_rows(conn, "street_obs", box, "captured_at", OBS_WINDOW_DAYS):
        if o["night"]:
            out.append({"lat": o["lat"], "lon": o["lon"], "lighting": o["lighting"], "source": "rider_eyes",
                        "at": o["captured_at"]})
    for r in _box_rows(conn, "reports", box, "created_at", REPORT_WINDOW_DAYS):
        if r["kind"] in ("dark", "lit"):
            out.append({"lat": r["lat"], "lon": r["lon"], "lighting": 10 if r["kind"] == "dark" else 85,
                        "source": "worker_report", "at": r["created_at"]})
    return out


def map_cells(conn, box, cell_deg=0.0015):
    """Rider Eyes and worker reports grouped into ~150 m squares for the map."""
    cells = {}
    for ev in street_evidence(conn, box):
        key = (round(ev["lat"] / cell_deg), round(ev["lon"] / cell_deg))
        c = cells.setdefault(key, {"lat": key[0] * cell_deg, "lon": key[1] * cell_deg, "readings": 0,
                                   "reports": 0, "lighting_sum": 0, "newest": ev["at"]})
        c["readings" if ev["source"] == "rider_eyes" else "reports"] += 1
        c["lighting_sum"] += ev["lighting"]
        c["newest"] = max(c["newest"], ev["at"])
    out = []
    for c in cells.values():
        n = c["readings"] + c["reports"]
        out.append({"lat": round(c["lat"], 5), "lon": round(c["lon"], 5), "lighting": round(c.pop("lighting_sum") / n),
                    **c})
    return out
