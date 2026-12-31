"""How community evidence enters the engine.

1. Place reports: workers who passed a place say it was closed or open. A report counts only
   near the hour it was made (a shop shut at 2 AM may be open at 9 PM). More "closed" than
   "open" reports near that hour makes the place closed; repeated "open" reports make a place
   with unknown hours count as probably open. Both are PROBABLE, never KNOWN.
2. Street light: Rider Eyes night readings and worker "dark" / "lit" reports along the route,
   averaged per stretch. Too little of the route observed -> UNKNOWN (left out of the score).
"""
from datetime import datetime, timedelta, timezone

from . import confidence as C
from . import geo

IST = timezone(timedelta(hours=5, minutes=30))
HOUR_WINDOW = 2            # a report counts within +-2 hours of the time of day it was made
OPEN_REPORTS_NEEDED = 2
NEAR_ROUTE_M = 60
STRETCH_M = 200
MIN_OBSERVED_SHARE = 0.25   # a quarter of the route must have been seen at night
RIDER_KNOWN_MIN = 60       # a Rider Eyes reading this fresh is live evidence
RIDER_PROBABLE_DAYS = 7


def _hour_gap(a, b):
    d = abs(a - b) % 24
    return min(d, 24 - d)


def place_override(poi, eta):
    """(is_open, label) decided by community reports at eta, or None when they say nothing."""
    reports = poi.get("community")
    if not reports:
        return None
    hour = eta.astimezone(IST).hour
    near = [r for r in reports if _hour_gap(r["hour"], hour) <= HOUR_WINDOW]
    closed = sum(1 for r in near if r["kind"] == "place_closed")
    opened = sum(1 for r in near if r["kind"] == "place_open")
    if closed and closed >= opened:
        return False, C.PROBABLE
    if opened >= OPEN_REPORTS_NEEDED and opened > closed:
        return True, C.PROBABLE
    return None


def _evidence_label(ev, now):
    if ev["source"] != "rider_eyes":
        return C.PROBABLE
    age = C.age_minutes(ev["at"], now)
    if age is None:
        return C.UNKNOWN
    if age <= RIDER_KNOWN_MIN:
        return C.KNOWN
    return C.PROBABLE if age <= RIDER_PROBABLE_DAYS * 24 * 60 else C.OUTDATED


def street_light(coords, evidence, now=None):
    """Street-light factor for a route. Returns {"score", "value", "label"}; score None = UNKNOWN."""
    now = now or datetime.now(timezone.utc)
    pts = geo.densify(coords)
    cum = geo.cumulative(pts)
    length = cum[-1] if cum else 0.0
    n_stretch = max(1, int(length // STRETCH_M) + (1 if length % STRETCH_M else 0))
    stretches = {}
    used, dark_reports, labels = 0, 0, []
    for ev in evidence or []:
        dist, pos = geo.project((ev["lat"], ev["lon"]), pts, cum)
        if dist > NEAR_ROUTE_M:
            continue
        idx = min(n_stretch - 1, int(pos // STRETCH_M))
        stretches.setdefault(idx, []).append(ev["lighting"])
        labels.append(_evidence_label(ev, now))
        used += 1
        if ev["source"] == "worker_report" and ev["lighting"] < 35:
            dark_reports += 1
    share = len(stretches) / n_stretch
    value = {"observed_share": round(share, 2), "readings": used, "dark_reports": dark_reports,
             "darkest_stretch_m": None}
    if not stretches:
        return {"score": None, "value": value, "label": C.UNKNOWN}
    means = {i: sum(v) / len(v) for i, v in stretches.items()}
    darkest = min(means, key=means.get)
    value["darkest_stretch_m"] = darkest * STRETCH_M
    value["lighting"] = round(sum(means.values()) / len(means))
    if share < MIN_OBSERVED_SHARE:
        return {"score": None, "value": value, "label": C.UNKNOWN}
    # The darkest observed stretch matters most at night: blend the average with the worst stretch.
    score = (0.6 * (sum(means.values()) / len(means)) + 0.4 * means[darkest]) / 100.0
    return {"score": max(0.0, min(1.0, score)), "value": value, "label": C.worst(labels)}
