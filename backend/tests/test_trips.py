"""Trips, check-ins, the dead-man switch, SOS over the internet and the contacts' live page."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import alerts, community, main, trips

IST = timezone(timedelta(hours=5, minutes=30))
HOME = {"lat": 21.1500, "lon": 79.1000}
START = {"lat": 21.1400, "lon": 79.0800}  # about 2.3 km from HOME


@pytest.fixture(autouse=True)
def sms_log(monkeypatch):
    monkeypatch.setenv("SMS_PROVIDER", "log")
    monkeypatch.delenv("PUBLIC_URL", raising=False)


@pytest.fixture
def client():
    return TestClient(main.app)


def signup(client, phone="9876543210", contact="9123456789"):
    r = client.post("/users", json={"name": "Asha Devi", "phone": phone,
                                    "contacts": [{"name": "Ravi", "phone": contact}]})
    return {"Authorization": f"Bearer {r.json()['token']}"}


@pytest.fixture
def auth(client):
    return signup(client)


def texts(kind=None):
    conn = community.connect()
    try:
        q = "SELECT kind, phone, body, status FROM alerts" + (" WHERE kind = ?" if kind else "") + " ORDER BY id"
        return [dict(r) for r in conn.execute(q, (kind,) if kind else ())]
    finally:
        conn.close()


def watchdog(now):
    conn = community.connect()
    try:
        return trips.run_watchdog(conn, now)
    finally:
        conn.close()


def start(client, auth, background=True, reach_by=None):
    body = {"destination": HOME, "destination_name": "Home", "background": background}
    if reach_by:
        body["reach_by"] = reach_by.isoformat()
    r = client.post("/trips", json=body, headers=auth)
    assert r.status_code == 201, r.text
    return r.json()


def now_utc():
    return datetime.now(timezone.utc)


def test_trips_need_an_account(client):
    assert client.post("/trips", json={}).status_code == 401
    assert client.post("/sos", json={}).status_code == 401


def test_start_trip_returns_private_link(client, auth):
    t = start(client, auth)
    assert t["status"] == "active" and t["checkin_every_s"] == 120 and t["silence_minutes"] == 10
    assert "/t/" in t["link"] and len(t["link"].rsplit("/", 1)[1]) >= 20
    assert client.get("/trips/active", headers=auth).json()["trip"]["id"] == t["id"]


def test_new_trip_replaces_old_one(client, auth):
    a, b = start(client, auth), start(client, auth)
    assert a["id"] != b["id"]
    assert client.get("/trips/active", headers=auth).json()["trip"]["id"] == b["id"]


def test_checkin_and_arrival_ends_trip(client, auth):
    t = start(client, auth)
    r = client.post(f"/trips/{t['id']}/checkins", json={"points": [{**START, "battery": 64}]}, headers=auth)
    assert r.json() == {"status": "active", "arrived": False, "next_in_s": 120}
    r = client.post(f"/trips/{t['id']}/checkins", json={"points": [{"lat": 21.1505, "lon": 79.1003}]}, headers=auth)
    assert r.json()["arrived"] is True
    assert client.get("/trips/active", headers=auth).json()["trip"] is None
    assert texts("safe") == []  # nobody was alerted, so nobody is told "safe"


def test_other_users_cannot_touch_my_trip(client, auth):
    t = start(client, auth)
    other = signup(client, phone="9000000001", contact="9000000002")
    assert client.post(f"/trips/{t['id']}/checkins", json={"points": [START]}, headers=other).status_code == 404
    assert client.post(f"/trips/{t['id']}/end", headers=other).status_code == 404


def test_silent_phone_alerts_contacts_once(client, auth):
    t = start(client, auth)
    client.post(f"/trips/{t['id']}/checkins", json={"points": [START]}, headers=auth)
    assert watchdog(now_utc() + timedelta(minutes=5))["silent"] == []
    later = now_utc() + timedelta(minutes=11)
    assert watchdog(later)["silent"] == [t["id"]]
    assert watchdog(later + timedelta(minutes=1))["silent"] == []  # not twice
    sent = texts("silent")
    assert len(sent) == 1 and sent[0]["phone"] == "+919123456789"
    assert "Asha" in sent[0]["body"] and t["link"] in sent[0]["body"] and sent[0]["status"] == "logged"


def test_phone_back_online_tells_contacts_and_rearms(client, auth):
    t = start(client, auth)
    watchdog(now_utc() + timedelta(minutes=11))
    client.post(f"/trips/{t['id']}/checkins", json={"points": [START]}, headers=auth)
    assert len(texts("back_online")) == 1
    assert watchdog(now_utc() + timedelta(minutes=12))["silent"] == [t["id"]]  # silent again: alerted again


def test_browser_trips_are_not_silence_alerted(client, auth):
    """A closed browser tab is not a missing worker; only the late alert applies."""
    t = start(client, auth, background=False)
    assert t["silence_minutes"] is None
    assert watchdog(now_utc() + timedelta(minutes=30))["silent"] == []


def test_late_alert_after_reach_by_plus_grace(client, auth):
    due = now_utc() + timedelta(minutes=20)
    t = start(client, auth, background=False, reach_by=due)
    assert watchdog(due + timedelta(minutes=10))["late"] == []
    assert watchdog(due + timedelta(minutes=16))["late"] == [t["id"]]
    assert "has not reached home" in texts("late")[0]["body"]


def test_ending_after_an_alert_tells_contacts_safe(client, auth):
    t = start(client, auth)
    watchdog(now_utc() + timedelta(minutes=11))
    r = client.post(f"/trips/{t['id']}/end", headers=auth)
    assert r.json()["status"] == "ended"
    assert "safe" in texts("safe")[0]["body"]


def test_old_trips_expire_without_alerts(client, auth):
    t = start(client, auth, background=False)
    assert watchdog(now_utc() + timedelta(hours=9))["expired"] == [t["id"]]
    assert [r["kind"] for r in texts()] == ["contact_added"]


def test_sos_over_internet_without_trip(client, auth):
    r = client.post("/sos", json={**START, "battery": 30, "source": "button", "sms_sent": 0}, headers=auth)
    assert r.status_code == 201
    out = r.json()
    assert out["sent"] == 1 and out["deduped"] is False and out["trip"]["kind"] == "sos"
    body = texts("sos")[0]["body"]
    assert body.startswith("NISAARTHI SOS: Asha needs help") and out["trip"]["link"] in body and "112" in body


def test_sos_is_deduplicated(client, auth):
    """The Android service and the app may both send the same SOS."""
    t = start(client, auth)
    assert client.post("/sos", json={"trip_id": t["id"], **START}, headers=auth).json()["deduped"] is False
    assert client.post("/sos", json={**START}, headers=auth).json()["deduped"] is True
    assert len(texts("sos")) == 1


def test_sos_near_home_keeps_trip_open(client, auth):
    t = start(client, auth)
    client.post("/sos", json={"trip_id": t["id"], "lat": 21.1501, "lon": 79.1001}, headers=auth)
    assert client.get("/trips/active", headers=auth).json()["trip"]["id"] == t["id"]


def test_live_page_shows_location_only_while_needed(client, auth):
    t = start(client, auth)
    code = t["link"].rsplit("/", 1)[1]
    client.post(f"/trips/{t['id']}/checkins", json={"points": [{**START, "battery": 50}]}, headers=auth)
    d = client.get(f"/t/{code}/data").json()
    assert d["state"] == "active" and d["name"] == "Asha" and d["last"]["battery"] == 50 and len(d["trail"]) == 1
    assert "phone" not in str(d)  # contacts' numbers are never on the page
    page = client.get(f"/t/{code}")
    assert page.status_code == 200 and "NISAARTHI" in page.text and page.headers["cache-control"] == "no-store"

    client.post("/sos", json={**START}, headers=auth)
    assert client.get(f"/t/{code}/data").json()["state"] == "sos"

    client.post(f"/trips/{t['id']}/end", headers=auth)
    d = client.get(f"/t/{code}/data").json()
    assert d["state"] == "ended" and "last" not in d
    assert client.get("/t/not-a-real-code").status_code == 404


def test_live_page_expires(client, auth):
    t = start(client, auth)
    code = t["link"].rsplit("/", 1)[1]
    conn = community.connect()
    try:
        trip = trips._row(conn, t["id"])
        trips.end_trip(conn, trip, "expired", now_utc())
        assert trips.public_view(conn, code, now_utc() + timedelta(hours=25))["state"] == "expired"
    finally:
        conn.close()


def test_checkins_deleted_after_a_week(client, auth):
    t = start(client, auth)
    client.post(f"/trips/{t['id']}/checkins", json={"points": [START]}, headers=auth)
    client.post(f"/trips/{t['id']}/end", headers=auth)
    assert watchdog(now_utc() + timedelta(days=8))["purged"] == 1


def test_offline_points_keep_their_time(client, auth):
    t = start(client, auth)
    early = (now_utc() - timedelta(minutes=3)).astimezone(IST).isoformat()
    client.post(f"/trips/{t['id']}/checkins", json={"points": [{**START, "at": early}]}, headers=auth)
    code = t["link"].rsplit("/", 1)[1]
    seen = datetime.fromisoformat(client.get(f"/t/{code}/data").json()["last"]["at"])
    assert abs((now_utc() - seen).total_seconds() - 180) < 5


def test_public_url_used_in_links(client, auth, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nisaarthi.example.org/")
    assert start(client, auth)["link"].startswith("https://nisaarthi.example.org/t/")


def test_sms_failure_is_logged_not_raised(monkeypatch):
    monkeypatch.setenv("SMS_PROVIDER", "fast2sms")
    monkeypatch.delenv("FAST2SMS_API_KEY", raising=False)
    conn = community.connect()
    try:
        res = alerts.send(conn, ["+919123456789"], "test", "sos")
        assert res == {"sent": 0, "failed": 1, "provider": "fast2sms"}
        assert conn.execute("SELECT status FROM alerts").fetchone()["status"] == "failed"
    finally:
        conn.close()


def test_background_service_turns_on_silence_watch(client, auth):
    """The app starts the trip; the Android service's first check-in says it runs in the background."""
    t = start(client, auth, background=False)
    assert watchdog(now_utc() + timedelta(minutes=11))["silent"] == []
    client.post(f"/trips/{t['id']}/checkins", json={"points": [], "background": True}, headers=auth)
    assert watchdog(now_utc() + timedelta(minutes=11))["silent"] == [t["id"]]


def checkin(client, auth, t, **body):
    return client.post(f"/trips/{t['id']}/checkins", json={"points": [], "background": True, **body}, headers=auth)


def test_sim_pulled_out_alerts_contacts_once(client, auth):
    t = start(client, auth)
    client.post(f"/trips/{t['id']}/checkins", json={"points": [{**START, "sim": "ready"}], "background": True},
                headers=auth)
    checkin(client, auth, t, sim="absent")
    checkin(client, auth, t, sim="absent")
    sent = texts("sim_removed")
    assert len(sent) == 1 and "SIM card was removed from Asha's phone" in sent[0]["body"] and t["link"] in sent[0]["body"]
    code = t["link"].rsplit("/", 1)[1]
    assert client.get(f"/t/{code}/data").json()["state"] == "sim_removed"


def test_phone_without_sim_never_sim_alerts(client, auth):
    t = start(client, auth)
    checkin(client, auth, t, sim="absent")
    checkin(client, auth, t, sim="absent")
    assert texts("sim_removed") == []


def test_silence_alert_comes_sooner_after_sim_removed(client, auth):
    t = start(client, auth)
    checkin(client, auth, t, sim="ready")
    checkin(client, auth, t, sim="absent")
    assert watchdog(now_utc() + timedelta(minutes=5))["silent"] == [t["id"]]


def test_sim_state_from_points_also_counts(client, auth):
    t = start(client, auth)
    client.post(f"/trips/{t['id']}/checkins", json={"points": [{**START, "sim": "ready"}]}, headers=auth)
    client.post(f"/trips/{t['id']}/checkins", json={"points": [{**START, "sim": "absent"}]}, headers=auth)
    assert len(texts("sim_removed")) == 1


def test_safe_message_after_sim_alert(client, auth):
    t = start(client, auth)
    checkin(client, auth, t, sim="ready")
    checkin(client, auth, t, sim="absent")
    client.post(f"/trips/{t['id']}/end", headers=auth)
    assert len(texts("safe")) == 1


def test_new_contacts_are_told_once(client, auth):
    assert len(texts("contact_added")) == 1 and "added you as an emergency contact" in texts("contact_added")[0]["body"]
    client.put("/users/me/contacts", json={"contacts": [{"name": "Ravi", "phone": "9123456789"},
                                                         {"name": "Meena", "phone": "9000000003"}]}, headers=auth)
    sent = texts("contact_added")
    assert [r["phone"] for r in sent] == ["+919123456789", "+919000000003"]  # Ravi is not told twice


# ---- Bluetooth SOS relay ----

def beacon(client, auth):
    r = client.get("/users/me/beacon", headers=auth)
    assert r.status_code == 200
    return r.json()["code"]


def test_beacon_code_is_stable(client, auth):
    code = beacon(client, auth)
    assert len(code) == 16 and int(code, 16) >= 0
    assert beacon(client, auth) == code


def test_relayed_sos_texts_contacts_once(client, auth):
    code = beacon(client, auth)
    helper = signup(client, phone="9000000011", contact="9000000012")
    r = client.post("/sos/relay", json={"code": code, "relay_lat": 21.141, "relay_lon": 79.081, "rssi": -70}, headers=helper)
    assert r.json() == {"accepted": True}
    sent = texts("sos")
    assert len(sent) == 1 and sent[0]["phone"] == "+919123456789" and "over Bluetooth" in sent[0]["body"]
    # Heard again a minute later (or by another phone): location update, no second SMS
    client.post("/sos/relay", json={"code": code, "lat": 21.142, "lon": 79.082}, headers=helper)
    assert len(texts("sos")) == 1
    t = client.get("/trips/active", headers=auth).json()["trip"]
    d = client.get(f"/t/{t['link'].rsplit('/', 1)[1]}/data").json()
    assert d["state"] == "sos" and d["last"]["lat"] == 21.142


def test_relay_reveals_nothing_and_ignores_unknown_or_own_codes(client, auth):
    code = beacon(client, auth)
    assert client.post("/sos/relay", json={"code": "0123456789abcdef"}, headers=auth).json() == {"accepted": False}
    assert client.post("/sos/relay", json={"code": code}, headers=auth).json() == {"accepted": False}  # own beacon
    assert texts("sos") == []
    assert client.post("/sos/relay", json={"code": "not-hex"}, headers=auth).status_code == 422
    assert client.post("/sos/relay", json={"code": code}).status_code == 401


def test_relay_rate_limit(client, auth, monkeypatch):
    monkeypatch.setattr(trips, "RELAY_PER_HOUR", 2)
    for _ in range(2):
        client.post("/sos/relay", json={"code": "0123456789abcdef"}, headers=auth)
    assert client.post("/sos/relay", json={"code": "0123456789abcdef"}, headers=auth).status_code == 429
