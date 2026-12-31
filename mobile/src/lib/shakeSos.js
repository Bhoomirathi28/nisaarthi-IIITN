// Bridge to the native shake-for-SOS service (android/.../ShakeSosPlugin.kt).
// Runs only during a trip: started when the routes page opens, stopped on "End trip", on arrival,
// or by the service itself an hour after the reach-by time. In the browser it does nothing,
// and the in-app shake detector (lib/native.js) is used instead.
import { Capacitor, registerPlugin } from "@capacitor/core";
import { getApiBase, getToken } from "../api";

const ShakeSos = registerPlugin("ShakeSos");
export const shakeAvailable = Capacitor.isNativePlatform() && Capacitor.getPlatform() === "android";

const HOUR = 3600 * 1000;

export async function status() {
  if (!shakeAvailable) return { available: false, running: false };
  try {
    return await ShakeSos.status();
  } catch {
    return { available: false, running: false };
  }
}

// Location is required (the SMS carries it); SMS and notifications are asked for at the same time.
export async function askPermissions() {
  if (!shakeAvailable) return null;
  try {
    return await ShakeSos.requestPermissions({ permissions: ["location", "sms", "notifications", "bluetooth"] });
  } catch {
    return null;
  }
}

/**
 * Start (or update) protection for this trip. t: translate function, for texts in the user's language.
 * serverTrip: the trip on the server, if any. The service then checks in every 2 minutes with the app
 * closed (so a silent phone alerts the contacts) and sends an SOS over the internet as well as by SMS.
 */
export async function startTrip({ contacts, settings, plan, t, serverTrip, beacon }) {
  if (!shakeAvailable) return { available: false, running: false };
  const deadline = plan?.deadline ? new Date(plan.deadline).getTime() : null;
  const departure = plan?.departure ? new Date(plan.departure).getTime() : Date.now();
  const endAt = deadline ? deadline + HOUR : Math.max(Date.now(), departure) + 6 * HOUR;
  await askPermissions();
  try {
    await ShakeSos.start({
      contacts: contacts.map(({ name, phone }) => ({ name, phone })),
      message: t("sms_body"),          // {lat} and {lon} are filled in on the phone
      noLocationMessage: t("sms_no_loc"),
      sensitivity: settings.sensitivity || "normal",
      shake: settings.shake !== false,
      beacon: beacon || "",               // broadcast over Bluetooth after an SOS
      relay: settings.relay !== false,    // listen for other people's Bluetooth SOS and pass it on
      // Server address and account, for an SOS over the internet (no SIM needed)
      api: getToken() && getApiBase() ? { url: getApiBase(), token: getToken() } : null,
      // The server trip, for check-ins every 2 minutes with the app closed
      server: serverTrip ? { tripId: serverTrip.id, checkinEverySec: serverTrip.checkin_every_s || 120 } : null,
      sirenAuto: settings.sirenAuto !== false,
      countdown: 5,
      endAt,
      texts: {
        runningTitle: t("shake_on_title"),
        runningText: settings.shake !== false ? t("shake_on_text") : t("watch_on_text"),
        endTrip: t("end_trip"),
        countdown: t("sos_countdown_n"),
        cancel: t("cancel"),
        sent: t("sos_sent_n"),
        sentFailed: t("sos_sms_failed"),
        stopSiren: t("siren_stop"),
        call112: t("call112"),
        relayTitle: t("relay_title"),
        relayText: t("relay_text"),
      },
    });
  } catch (e) {
    return { available: true, running: false, error: e?.code || "start_failed" };
  }
  return status();
}

export async function endTrip() {
  if (shakeAvailable) await ShakeSos.stop().catch(() => {});
}

/** Bluetooth SOS beacon for an SOS pressed in the app (Android only). */
export async function startBeacon(code, loc) {
  if (!shakeAvailable || !code) return false;
  try {
    return (await ShakeSos.startBeacon({ code, lat: loc?.lat ?? null, lon: loc?.lon ?? null })).on;
  } catch {
    return false;
  }
}
export const stopBeacon = () => shakeAvailable && ShakeSos.stopBeacon().catch(() => {});

export const cancelSos = () => shakeAvailable && ShakeSos.cancelSos().catch(() => {});
export const stopNativeSiren = () => shakeAvailable && ShakeSos.stopSiren().catch(() => {});
export const openFullScreenSettings = () => ShakeSos.openFullScreenSettings().catch(() => {});
export const openBatterySettings = () => ShakeSos.openBatterySettings().catch(() => {});

/** Listen to "sos", "trip" and "siren" events. Returns an unsubscribe function. */
export function onShakeEvents(handlers) {
  if (!shakeAvailable) return () => {};
  const subs = Object.entries(handlers).map(([event, cb]) => ShakeSos.addListener(event, cb));
  return () => subs.forEach((s) => Promise.resolve(s).then((h) => h.remove()));
}
