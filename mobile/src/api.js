// VITE_API_URL=same-origin is for the web deployment, where the backend serves the app itself.
const ENV_URL = import.meta.env.VITE_API_URL;
// With no address set: in a browser, the backend on the same computer (port 8000); in the Android
// emulator, 10.0.2.2 (the computer running the emulator).
const isNativeApp = typeof window !== "undefined" && !!window.Capacitor?.isNativePlatform?.();
const browserDefault = typeof window !== "undefined" && window.location?.hostname
  ? `${window.location.protocol === "https:" ? "https" : "http"}://${window.location.hostname}:8000`
  : "http://localhost:8000";
const DEFAULT_URL = ENV_URL === "same-origin" ? "" : (ENV_URL || (isNativeApp ? "http://10.0.2.2:8000" : browserDefault));
let base = DEFAULT_URL;
let token = null;
export const setToken = (t) => { token = t; };
export const getToken = () => token;

export const setApiBase = (url) => {
  base = (url || DEFAULT_URL).replace(/\/+$/, "");
};
export const getApiBase = () => base;
export const defaultApiBase = DEFAULT_URL;

async function request(path, options = {}, timeoutMs = 45000) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(`${base}${path}`, {
      ...options,
      signal: ctrl.signal,
      headers: {
        "Content-Type": "application/json",
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...(options.headers || {}),
      },
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return await res.json();
  } finally {
    clearTimeout(timer);
  }
}

export const api = {
  health: () => request("/health", {}, 5000),
  demo: () => request("/demo", {}, 8000),
  plan: (body) => request("/plan", { method: "POST", body: JSON.stringify(body) }),
  signup: (body) => request("/users", { method: "POST", body: JSON.stringify(body) }, 15000),
  me: () => request("/users/me", {}, 8000),
  updateMe: (body) => request("/users/me", { method: "PATCH", body: JSON.stringify(body) }, 8000),
  updateContacts: (contacts) => request("/users/me/contacts", { method: "PUT", body: JSON.stringify({ contacts }) }, 8000),
  searchPlaces: (text, near) => {
    const q = new URLSearchParams({ text });
    if (near) { q.set("lat", near.lat); q.set("lon", near.lon); }
    return request(`/places/search?${q}`, {}, 8000);
  },
  help: (lat, lon) => request(`/help/nearby?lat=${lat}&lon=${lon}`, {}, 30000),
  feedback: (body) => request("/feedback", { method: "POST", body: JSON.stringify(body) }, 15000),
  report: (body) => request("/reports", { method: "POST", body: JSON.stringify(body) }, 10000),
  // Trips on the server: check-ins, the dead-man switch, SOS over the internet
  tripStart: (body) => request("/trips", { method: "POST", body: JSON.stringify(body) }, 10000),
  tripCheckins: (id, points) => request(`/trips/${id}/checkins`, { method: "POST", body: JSON.stringify({ points }) }, 15000),
  tripEnd: (id) => request(`/trips/${id}/end`, { method: "POST" }, 10000),
  beacon: () => request("/users/me/beacon", {}, 8000),
  sos: (body) => request("/sos", { method: "POST", body: JSON.stringify(body) }, 12000),
  communityNear: (lat, lon) => request(`/community/near?lat=${lat}&lon=${lon}`, {}, 10000),
  // Rider Eyes: one camera frame as multipart form data (the server keeps only the scores)
  riderFrame: async (blob, { lat, lon, capturedAt }) => {
    const form = new FormData();
    form.append("image", blob, "frame.jpg");
    form.append("lat", String(lat));
    form.append("lon", String(lon));
    if (capturedAt) form.append("captured_at", capturedAt);
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 20000);
    try {
      const res = await fetch(`${base}/rider-eyes/frame`, {
        method: "POST", body: form, signal: ctrl.signal,
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      return await res.json();
    } finally {
      clearTimeout(timer);
    }
  },
};
