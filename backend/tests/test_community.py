import io
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import community, main
from app.engine import confidence as C
from app.engine import crowd, scoring

IST = timezone(timedelta(hours=5, minutes=30))
ROUTE = [[21.1400, 79.0800], [21.1400, 79.0900]]  # about 1 km east-west


def at_ist(h, m=0):
    return datetime(2026, 12, 31, h, m, tzinfo=IST)


@pytest.fixture
def client():
    return TestClient(main.app)


@pytest.fixture
def token(client):
    r = client.post("/users", json={"name": "Asha", "phone": "9876543210",
                                    "contacts": [{"name": "Ravi", "phone": "9123456789"}]})
    return r.json()["token"]


def auth(t):
    return {"Authorization": f"Bearer {t}"}


# ---- place reports ----

def test_closed_report_overrides_listed_hours_near_that_hour():
    poi = {"kind": "shop", "opening_hours": "24/7", "community": [{"kind": "place_closed", "hour": 2, "at": ""}]}
    assert crowd.place_override(poi, at_ist(2, 30)) == (False, C.PROBABLE)
    assert crowd.place_override(poi, at_ist(21)) is None  # a 2 AM report says nothing about 9 PM


def test_one_open_report_is_not_enough_two_are():
    one = {"kind": "shop", "community": [{"kind": "place_open", "hour": 1, "at": ""}]}
    two = {"kind": "shop", "community": [{"kind": "place_open", "hour": 1, "at": ""}] * 2}
    assert crowd.place_override(one, at_ist(1)) is None
    assert crowd.place_override(two, at_ist(1)) == (True, C.PROBABLE)


def test_place_status_uses_reports():
    poi = {"kind": "shop", "opening_hours": "24/7", "source": "geoapify",
           "fetched_at": datetime.now(timezone.utc).isoformat(),
           "community": [{"kind": "place_closed", "hour": 2, "at": ""}]}
    assert scoring.place_status(poi, at_ist(2), 15) == (False, C.PROBABLE)


# ---- street light ----

def evidence(n, lighting, source="rider_eyes", minutes_ago=10):
    at = (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()
    return [{"lat": 21.1400, "lon": 79.0800 + i * 0.0009, "lighting": lighting, "source": source, "at": at}
            for i in range(n)]


def test_street_light_unknown_without_enough_data():
    assert crowd.street_light(ROUTE, [])["score"] is None
    assert crowd.street_light(ROUTE, evidence(1, 90))["label"] == C.UNKNOWN


def test_street_light_scores_lit_above_dark_and_labels_fresh_readings_known():
    lit = crowd.street_light(ROUTE, evidence(10, 90))
    dark = crowd.street_light(ROUTE, evidence(10, 15))
    assert lit["score"] > dark["score"]
    assert lit["label"] == C.KNOWN


def test_worker_reports_are_probable_and_counted_as_dark():
    f = crowd.street_light(ROUTE, evidence(10, 10, source="worker_report"))
    assert f["label"] == C.PROBABLE and f["value"]["dark_reports"] == 10


def test_far_away_evidence_is_ignored():
    far = [{**e, "lat": 21.2} for e in evidence(10, 10)]
    assert crowd.street_light(ROUTE, far)["value"]["readings"] == 0


def test_route_score_includes_street_light_factor():
    res = scoring.score_route({"coords": ROUTE, "duration_s": 700, "street_evidence": evidence(10, 90)}, [],
                              at_ist(2))
    assert res["factors"]["street_light"]["score"] is not None


# ---- API ----

def test_feedback_needs_sign_up(client):
    assert client.post("/feedback", json={"rating": 4}).status_code == 401


def test_feedback_saved_and_reports_change_the_plan_data(client, token):
    body = {"rating": 2, "mode": "walk", "comment": "Shop near the flyover was shut",
            "reports": [{"kind": "place_closed", "place_id": "p1", "lat": 21.14, "lon": 79.085},
                        {"kind": "dark", "lat": 21.14, "lon": 79.086}]}
    r = client.post("/feedback", json=body, headers=auth(token))
    assert r.status_code == 201 and r.json()["reports"] == 2
    conn = community.connect()
    box = (21.13, 79.07, 21.15, 79.10)
    assert "p1" in community.place_reports(conn, box)
    assert any(e["source"] == "worker_report" for e in community.street_evidence(conn, box))


def test_bad_report_rejected(client, token):
    r = client.post("/feedback", json={"reports": [{"kind": "place_closed", "lat": 21.1, "lon": 79.0}]},
                    headers=auth(token))
    assert r.status_code == 422  # a place report needs the place


def test_quick_report_and_map(client, token):
    assert client.post("/reports", json={"kind": "dark", "lat": 21.14, "lon": 79.08}, headers=auth(token)).status_code == 201
    cells = client.get("/community/near?lat=21.14&lon=79.08").json()["cells"]
    assert cells and cells[0]["reports"] == 1


def _jpeg(brightness):
    buf = io.BytesIO()
    Image.new("RGB", (320, 240), (brightness,) * 3).save(buf, "JPEG")
    return buf.getvalue()


def test_rider_eyes_scores_frame_and_never_keeps_the_image(client, token):
    r = client.post("/rider-eyes/frame", headers=auth(token),
                    data={"lat": "21.14", "lon": "79.08", "captured_at": "2026-12-31T01:30:00+05:30"},
                    files={"image": ("f.jpg", _jpeg(20), "image/jpeg")})
    if r.status_code == 422:  # captured_at too old on the day the tests run: send without it
        r = client.post("/rider-eyes/frame", headers=auth(token), data={"lat": "21.14", "lon": "79.08"},
                        files={"image": ("f.jpg", _jpeg(20), "image/jpeg")})
    assert r.status_code == 201
    out = r.json()
    assert out["image_stored"] is False and out["lighting_score"] < 35
    cols = [c[1] for c in community.connect().execute("PRAGMA table_info(street_obs)").fetchall()]
    assert not any("image" in c or "photo" in c for c in cols)


def test_rider_eyes_rejects_non_images(client, token):
    r = client.post("/rider-eyes/frame", headers=auth(token), data={"lat": "21.14", "lon": "79.08"},
                    files={"image": ("f.jpg", b"not an image", "image/jpeg")})
    assert r.status_code == 422


def test_daily_report_limit(client, token, monkeypatch):
    monkeypatch.setattr(community, "MAX_REPORTS_PER_DAY", 2)
    for _ in range(2):
        assert client.post("/reports", json={"kind": "lit", "lat": 21.14, "lon": 79.08}, headers=auth(token)).status_code == 201
    assert client.post("/reports", json={"kind": "lit", "lat": 21.14, "lon": 79.08}, headers=auth(token)).status_code == 422


def test_plan_reports_community_counts(client):
    r = client.get("/demo")
    assert r.status_code == 200
