// The server side of a trip: what keeps working when the SIM is gone, the phone has no signal,
// or the phone is switched off.
//  - startServerTrip: the server watches the trip (reach-by time, and on Android a silent phone).
//  - check-ins: the location every 2 minutes. On Android the background service sends them itself
//    (ShakeService.kt), so they continue with the app closed; here they run while the app is open.
//    Points taken offline wait in a queue and go out later with their own time.
//  - sendSosOnline: SOS over Wi-Fi or mobile data; the server texts every contact a live-location link.
import { api, getToken } from "../api";
import { getLocation, load, save } from "./native";

const KEY = "serverTrip";
const QUEUE = "checkinQueue";
const MAX_QUEUE = 100;
const EVERY_MS = 2 * 60 * 1000;
const SOS_RETRY_MS = 15000;
const SOS_TRIES = 20; // keeps trying for 5 minutes

let timer = null;

export const loadServerTrip = () => load(KEY, null);

/** The code this phone broadcasts over Bluetooth in an SOS. Fetched once and kept, so it works offline. */
export async function ensureBeacon() {
  const saved = await load("beacon", null);
  if (saved || !getToken()) return saved;
  try {
    const { code } = await api.beacon();
    await save("beacon", code);
    return code;
  } catch {
    return null;
  }
}

async function battery() {
  try {
    const b = await navigator.getBattery?.();
    return b ? Math.round(b.level * 100) : null;
  } catch {
    return null;
  }
}

/** Returns the server trip, or null (offline, or the account is not on the server yet). */
export async function startServerTrip(plan) {
  if (!getToken()) return null;
  const dest = plan?.trip?.destination;
  try {
    const t = await api.tripStart({
      destination: dest ? { lat: dest.lat, lon: dest.lon } : null,
      destination_name: dest?.name || null,
      reach_by: plan?.deadline || null,
      background: false, // the Android service switches this on with its first check-in
    });
    await save(KEY, t);
    await save(QUEUE, []);
    return t;
  } catch {
    return null;
  }
}

export async function endServerTrip() {
  stopCheckins();
  const t = await load(KEY, null);
  await save(KEY, null);
  if (t) api.tripEnd(t.id).catch(() => {});
}

/** One check-in now. onArrived is called when the server says the worker reached home. */
export async function checkIn(onArrived) {
  const t = await load(KEY, null);
  if (!t) return;
  const loc = await getLocation();
  const queue = await load(QUEUE, []);
  if (loc) queue.push({ lat: loc.lat, lon: loc.lon, at: new Date().toISOString(), battery: await battery() });
  try {
    const res = await api.tripCheckins(t.id, queue.slice(-MAX_QUEUE));
    await save(QUEUE, []);
    if (res.status === "ended") {
      await save(KEY, null);
      stopCheckins();
      if (res.arrived) onArrived?.();
    }
  } catch {
    await save(QUEUE, queue.slice(-MAX_QUEUE)); // offline: send with the next check-in
  }
}

/** Check-ins from the app (browser, or Android without the background service). */
export function startCheckins(onArrived) {
  stopCheckins();
  checkIn(onArrived);
  timer = setInterval(() => checkIn(onArrived), EVERY_MS);
}

export function stopCheckins() {
  if (timer) clearInterval(timer);
  timer = null;
}

/**
 * SOS over the internet. Retries every 15 s for 5 minutes until the server has it.
 * onStatus("sending" | "sent" | "failed", result). The server ignores a repeat within 2 minutes,
 * so it is safe if the Android service sends the same SOS.
 */
export async function sendSosOnline({ lat, lon, accuracy, source = "button", smsSent = null }, onStatus) {
  const t = await load(KEY, null);
  const body = { trip_id: t?.id || null, lat: lat ?? null, lon: lon ?? null, accuracy: accuracy ?? null,
                 at: new Date().toISOString(), battery: await battery(), source, sms_sent: smsSent };
  if (!getToken()) { onStatus?.("failed"); return null; }
  onStatus?.("sending");
  for (let i = 0; i < SOS_TRIES; i++) {
    try {
      const res = await api.sos(body);
      onStatus?.("sent", res);
      return res;
    } catch {
      onStatus?.("retrying");
      await new Promise((r) => setTimeout(r, SOS_RETRY_MS));
    }
  }
  onStatus?.("failed");
  return null;
}
