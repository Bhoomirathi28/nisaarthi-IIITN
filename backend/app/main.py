from datetime import datetime, timedelta, timezone
from typing import List, Literal, Optional

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

import asyncio
import io
import json
import logging
import os
from pathlib import Path

from fastapi.staticfiles import StaticFiles

from . import community, config, planner, trips, users
from .vision import street_check
from .services import keycheck, mockdata

log = logging.getLogger("nisaarthi")


def _watchdog_once():
    conn = community.connect()
    try:
        done = trips.run_watchdog(conn)
        if done["silent"] or done["late"]:
            log.warning("Watchdog alerts: %s", done)
    finally:
        conn.close()


async def _watchdog_loop(every):
    """The dead-man switch: checks every active trip once a minute (WATCHDOG_SECONDS, 0 turns it off)."""
    while True:
        try:
            await asyncio.to_thread(_watchdog_once)
        except Exception:
            log.exception("watchdog failed")
        await asyncio.sleep(every)


@asynccontextmanager
async def lifespan(_app):
    every = int(os.getenv("WATCHDOG_SECONDS", "60") or 0)
    task = asyncio.create_task(_watchdog_loop(every)) if every > 0 else None
    yield
    if task:
        task.cancel()


app = FastAPI(title="NISAARTHI API", version="0.2.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


class Point(BaseModel):
    lat: float
    lon: float


class PlanRequest(BaseModel):
    origin: Point
    destination: Point
    stops: List[Point] = Field(default_factory=list, max_length=3)  # optional stops, in order
    departure: Optional[str] = None  # ISO time the shift ends; defaults to now
    deadline: Optional[str] = None   # ISO time the worker must reach home by
    mode: Literal["walk", "motorcycle", "drive"] = "walk"


def _parse_time(value, fallback=None):
    if not value:
        return fallback
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(400, f"Bad time: {value}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone(timedelta(hours=5, minutes=30)))
    return dt


class ContactIn(BaseModel):
    name: str
    phone: str


class SignUp(BaseModel):
    name: str
    phone: str
    language: str = "en"
    contacts: List[ContactIn]


class ProfileUpdate(BaseModel):
    name: Optional[str] = None
    language: Optional[str] = None


class ContactsUpdate(BaseModel):
    contacts: List[ContactIn]


def db():
    conn = community.connect()
    try:
        yield conn
    finally:
        conn.close()


def current_user(authorization: Optional[str] = Header(None), conn=Depends(db)):
    token = (authorization or "").removeprefix("Bearer ").strip()
    user = users.user_for_token(conn, token)
    if not user:
        raise HTTPException(401, "not_signed_up")
    return user


def _bad(e):
    return HTTPException(422, str(e))


@app.post("/users", status_code=201)
def sign_up(body: SignUp, conn=Depends(db)):
    try:
        user, token = users.create_user(conn, body.name, body.phone, body.language,
                                        [c.model_dump() for c in body.contacts])
    except users.InvalidInput as e:
        raise _bad(e)
    trips.notify_new_contacts(conn, user)
    return {"user": user, "token": token}


@app.get("/users/me")
def me(user=Depends(current_user)):
    return user


@app.patch("/users/me")
def update_me(body: ProfileUpdate, user=Depends(current_user), conn=Depends(db)):
    try:
        return users.update_profile(conn, user["id"], body.name, body.language)
    except users.InvalidInput as e:
        raise _bad(e)


@app.put("/users/me/contacts")
def update_contacts(body: ContactsUpdate, user=Depends(current_user), conn=Depends(db)):
    try:
        contacts = users.replace_contacts(conn, user["id"], [c.model_dump() for c in body.contacts])
    except users.InvalidInput as e:
        raise _bad(e)
    trips.notify_new_contacts(conn, {**user, "contacts": contacts})
    return {"contacts": contacts}


@app.get("/health")
async def health(check: bool = False):
    """Which keys are set. With ?check=true, also tests each key with one small live call."""
    out = {
        "status": "ok",
        "force_mock": config.FORCE_MOCK,
        "sources": {
            "geoapify": bool(config.GEOAPIFY_API_KEY),
            "tavily": bool(config.TAVILY_API_KEY),
            "nebius": bool(config.NEBIUS_API_KEY and config.NEBIUS_MODEL),
            "tomtom": bool(config.TOMTOM_API_KEY),
            "mapillary": bool(config.MAPILLARY_TOKEN),
            "overpass": True,
            "open_meteo": True,
        },
    }
    if check:
        out["keys"] = await keycheck.check_all()
    return out


@app.get("/demo")
def demo():
    return mockdata.demo_trip()


@app.post("/plan")
async def plan(req: PlanRequest):
    now = datetime.now(timezone(timedelta(hours=5, minutes=30)))
    departure = _parse_time(req.departure, now)
    deadline = _parse_time(req.deadline)
    if deadline and deadline <= departure:
        deadline += timedelta(days=1)  # "reach by 03:00" after a 23:30 shift end
    return await planner.plan((req.origin.lat, req.origin.lon), (req.destination.lat, req.destination.lon),
                              departure, deadline, req.mode, [(s.lat, s.lon) for s in req.stops])


@app.get("/places/search")
async def places_search(text: str, lat: Optional[float] = None, lon: Optional[float] = None):
    """Autocomplete for the trip page, around the city (see SEARCH_RADIUS_KM)."""
    if len(text.strip()) < 3:
        return {"results": [], "state": "none"}
    near = (lat, lon) if lat is not None and lon is not None else None
    return await planner.search_places(text, near)


@app.get("/help/nearby")
async def help_nearby(lat: float, lon: float):
    now = datetime.now(timezone(timedelta(hours=5, minutes=30)))
    return await planner.help_nearby(lat, lon, now)


# ---- Street check (image processing; used by Rider Eyes in Phase 6) ----

STREET_INDEX = config.BASE_DIR / "data" / "street_index.json"


@app.post("/street-check")
async def street_check_image(image: UploadFile = File(...)):
    """Score how lit and active a street looks in one photo or CCTV frame."""
    data = await image.read()
    if len(data) > 8 * 1024 * 1024:
        raise HTTPException(413, "image_too_large")
    try:
        result = street_check.check(io.BytesIO(data))
    except Exception:
        raise HTTPException(422, "not_an_image")
    return result.to_dict()


@app.get("/street-check/trafficcam")
def trafficcam_summary(night_only: bool = True, limit: int = 50):
    """Results of scripts/build_street_index.py on the TrafficCAM dataset."""
    if not STREET_INDEX.exists():
        raise HTTPException(404, "Run scripts/download_trafficcam.sh and scripts/build_street_index.py first")
    index = json.loads(STREET_INDEX.read_text())
    clips = [c for c in index["clips"] if c["night_by_time"] or not night_only]
    return {"summary": index["summary"], "clips": clips[:limit]}


# ---- Community: post-trip feedback, quick reports, Rider Eyes ----

class ReportIn(BaseModel):
    kind: Literal["place_closed", "place_open", "dark", "lit"]
    lat: float
    lon: float
    place_id: Optional[str] = None
    place_name: Optional[str] = None


class FeedbackIn(BaseModel):
    rating: Optional[int] = Field(None, ge=1, le=5)
    mode: Optional[Literal["walk", "motorcycle", "drive"]] = None
    comment: Optional[str] = Field(None, max_length=300)
    reports: List[ReportIn] = Field(default_factory=list, max_length=community.MAX_REPORTS_PER_FEEDBACK)


@app.post("/feedback", status_code=201)
def feedback(body: FeedbackIn, user=Depends(current_user), conn=Depends(db)):
    """How the trip went, plus corrections: places that were closed or open, stretches that were dark or lit.
    Corrections feed back into scoring for everyone (PROBABLE, near the hour they were reported)."""
    try:
        return community.save_feedback(conn, user["id"], body.rating, body.mode, body.comment,
                                       [r.model_dump() for r in body.reports])
    except community.InvalidInput as e:
        raise _bad(e)


@app.post("/reports", status_code=201)
def quick_report(body: ReportIn, user=Depends(current_user), conn=Depends(db)):
    """One tap during a trip: "this stretch is dark", "this shop is closed"."""
    try:
        return community.save_report(conn, user["id"], body.model_dump())
    except community.InvalidInput as e:
        raise _bad(e)


@app.get("/community/near")
def community_near(lat: float, lon: float, radius_km: float = 2.0, conn=Depends(db)):
    """Street-light map squares (Rider Eyes readings and worker reports) around a point."""
    d = max(0.2, min(radius_km, 10.0)) / 111.0
    return {"cells": community.map_cells(conn, (lat - d, lon - d, lat + d, lon + d))}


@app.post("/rider-eyes/frame", status_code=201)
async def rider_eyes_frame(image: UploadFile = File(...), lat: float = Form(...), lon: float = Form(...),
                           captured_at: Optional[str] = Form(None), user=Depends(current_user), conn=Depends(db)):
    """A delivery rider's phone sends one camera frame. Only the lighting and activity scores are kept;
    the image is scored in memory and thrown away. Faces are never stored."""
    data = await image.read()
    if len(data) > 4 * 1024 * 1024:
        raise HTTPException(413, "image_too_large")
    try:
        result = street_check.check(io.BytesIO(data)).to_dict()
    except Exception:
        raise HTTPException(422, "not_an_image")
    finally:
        del data
    at = _parse_time(captured_at) if captured_at else None
    try:
        saved = community.save_street_obs(conn, user["id"], lat, lon, result, at)
    except community.InvalidInput as e:
        raise _bad(e)
    return {**{k: result[k] for k in ("lighting_score", "activity_score", "street_score", "verdict", "ir_mode")},
            "night": saved["night"], "image_stored": False}


# ---- Trips: check-ins, the dead-man switch and SOS over the internet (works with no SIM) ----

def _link_base(request: Request):
    """Links in alert SMS. PUBLIC_URL must be set to the server's public address in a deployment."""
    return (os.getenv("PUBLIC_URL", "").strip() or str(request.base_url)).rstrip("/")


class TripStart(BaseModel):
    destination: Optional[Point] = None
    destination_name: Optional[str] = Field(None, max_length=80)
    reach_by: Optional[str] = None
    background: bool = False   # true when the Android service checks in with the app closed


class CheckinPoint(BaseModel):
    lat: float
    lon: float
    at: Optional[str] = None
    accuracy: Optional[float] = None
    battery: Optional[int] = Field(None, ge=0, le=100)
    sim: Optional[str] = Field(None, max_length=20)
    net: Optional[str] = Field(None, max_length=20)


class CheckinsIn(BaseModel):
    points: List[CheckinPoint] = Field(default_factory=list, max_length=trips.MAX_POINTS)
    background: bool = False   # sent by the Android service: from now on a silent phone means an alert
    sim: Optional[Literal["ready", "absent", "other"]] = None  # SIM state now; "absent" after "ready" alerts contacts


class SosIn(BaseModel):
    trip_id: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    accuracy: Optional[float] = None
    at: Optional[str] = None
    battery: Optional[int] = Field(None, ge=0, le=100)
    source: Literal["shake", "button", "app", "sim_removed", "bluetooth"] = "app"
    sms_sent: Optional[int] = None   # how many SMS the phone itself managed to send
    background: bool = False


def _point(p):
    d = p.model_dump()
    d["at"] = _parse_time(p.at) if p.at else None
    return d


def _own(conn, user, trip_id):
    try:
        return trips.own_trip(conn, user["id"], trip_id)
    except trips.NotFound:
        raise HTTPException(404, "trip_not_found")


@app.post("/trips", status_code=201)
def trip_start(body: TripStart, request: Request, user=Depends(current_user), conn=Depends(db)):
    """Start watching a trip. Starting another one ends this one."""
    try:
        t = trips.start_trip(conn, user, dest=(body.destination.lat, body.destination.lon) if body.destination else None,
                             dest_name=body.destination_name, reach_by=_parse_time(body.reach_by),
                             background=body.background, link_base=_link_base(request))
    except trips.InvalidInput as e:
        raise _bad(e)
    return trips.summary(t)


@app.get("/trips/active")
def trip_active(user=Depends(current_user), conn=Depends(db)):
    t = trips.active_trip(conn, user["id"])
    return {"trip": trips.summary(t) if t else None}


@app.post("/trips/{trip_id}/checkins")
def trip_checkins(trip_id: str, body: CheckinsIn, user=Depends(current_user), conn=Depends(db)):
    """The phone's heartbeat: one or more locations (points saved offline carry their own time)."""
    t = _own(conn, user, trip_id)
    return trips.add_checkins(conn, t, [_point(p) for p in body.points], background=body.background, sim=body.sim)


@app.post("/trips/{trip_id}/end")
def trip_end(trip_id: str, user=Depends(current_user), conn=Depends(db)):
    """Finish trip / I'm safe. If contacts were alerted, they are told the worker is safe."""
    t = _own(conn, user, trip_id)
    return trips.summary(trips.end_trip(conn, t, "user"))


@app.post("/sos", status_code=201)
def sos(body: SosIn, request: Request, user=Depends(current_user), conn=Depends(db)):
    """SOS over Wi-Fi or mobile data: the server texts every contact a live-location link.
    The phone's own SMS may have failed (no SIM, SIM pulled out, no signal); this does not need it."""
    return trips.sos(conn, user, trip_id=body.trip_id, lat=body.lat, lon=body.lon, accuracy=body.accuracy,
                     at=_parse_time(body.at) if body.at else None, battery=body.battery, source=body.source,
                     background=body.background, link_base=_link_base(request))


class RelayIn(BaseModel):
    code: str = Field(..., pattern=r"^[0-9a-fA-F]{16}$")
    lat: Optional[float] = Field(None, ge=-90, le=90)        # position inside the beacon, if it had one
    lon: Optional[float] = Field(None, ge=-180, le=180)
    relay_lat: Optional[float] = Field(None, ge=-90, le=90)  # the relaying phone's own position
    relay_lon: Optional[float] = Field(None, ge=-180, le=180)
    rssi: Optional[int] = None


@app.get("/users/me/beacon")
def my_beacon(user=Depends(current_user), conn=Depends(db)):
    """The code this phone broadcasts over Bluetooth during an SOS. The phone keeps it for offline use."""
    return {"code": trips.beacon_code(conn, user["id"])}


@app.post("/sos/relay")
def sos_relay(body: RelayIn, request: Request, user=Depends(current_user), conn=Depends(db)):
    """A NISAARTHI phone heard a Bluetooth SOS from a phone with no SIM and no internet and passes it on.
    The server texts that person's contacts. The relayer is never told whose SOS it was."""
    try:
        return trips.relay(conn, user, code=body.code, lat=body.lat, lon=body.lon, relay_lat=body.relay_lat,
                           relay_lon=body.relay_lon, link_base=_link_base(request))
    except trips.InvalidInput as e:
        raise HTTPException(429, str(e))


@app.get("/t/{code}/data")
def trip_page_data(code: str, conn=Depends(db)):
    view = trips.public_view(conn, code)
    if not view:
        raise HTTPException(404, "not_found")
    return view


_TRIP_PAGE = (config.BASE_DIR / "app" / "templates" / "trip_page.html")


@app.get("/t/{code}", response_class=HTMLResponse)
def trip_page(code: str, conn=Depends(db)):
    """The private page linked from alert SMS: last known location, time and battery, refreshed every 30 s."""
    if not trips.public_view(conn, code):
        raise HTTPException(404, "not_found")
    return HTMLResponse(_TRIP_PAGE.read_text(encoding="utf-8"),
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                                 "X-Robots-Tag": "noindex"})


# ---- Web app: in a deployment the backend also serves the built app (mobile/dist) ----
# Mounted last, so every API route above wins. Set WEB_DIST to change the folder, or to "" to turn it off.
_web = os.getenv("WEB_DIST", str(config.BASE_DIR.parent / "mobile" / "dist"))
if _web and (Path(_web) / "index.html").exists():
    app.mount("/", StaticFiles(directory=_web, html=True), name="web")
