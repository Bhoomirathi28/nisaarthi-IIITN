import { useEffect, useRef, useState } from "react";
import { useT } from "../i18n";
import RouteMap from "../components/RouteMap";
import ScoreRing from "../components/ScoreRing";
import ConfidenceChip from "../components/ConfidenceChip";
import CoverageStrip from "../components/CoverageStrip";
import SirenButton from "../components/SirenButton";
import QuickReport from "../components/QuickReport";
import { IconPhone, IconPin } from "../components/Icons";
import { aged } from "../lib/labels";
import { openUrl } from "../lib/native";
import { call } from "../lib/sos";
import { clock, metres, minutesSince } from "../lib/time";
import { askPermissions, openBatterySettings, openFullScreenSettings } from "../lib/shakeSos";

const REPLAN_MS = 2 * 60 * 1000;

function bookingLinks(o, d) {
  return [
    { name: "Uber", url: `https://m.uber.com/ul/?action=setPickup&pickup[latitude]=${o.lat}&pickup[longitude]=${o.lon}&dropoff[latitude]=${d.lat}&dropoff[longitude]=${d.lon}` },
    { name: "Ola", url: `https://book.olacabs.com/?lat=${o.lat}&lng=${o.lon}&drop_lat=${d.lat}&drop_lng=${d.lon}` },
    { name: "Rapido", url: "https://www.rapido.bike/" },
  ];
}

function weatherText(w, t) {
  if (!w || w.label === "UNKNOWN") return null;
  if (w.thunderstorm) return t("w_storm");
  if (w.heavy_rain) return t("w_heavy");
  if (w.rain) return t("w_rain");
  if (w.fog) return t("w_fog");
  return t("w_clear");
}

// "12 Oct 2026", or "date unknown", so an old story is never read as a recent one
function reportDate(iso, t) {
  if (!iso) return t("date_unknown");
  return new Date(`${iso}T00:00:00`).toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" });
}

function Deadline({ f, t }) {
  if (f.buffer_min == null) return <span className="muted small">{t("no_deadline")}</span>;
  return f.feasible
    ? <span className="ok">{t("buffer_ok", { min: f.buffer_min })}</span>
    : <span className="late">{t("buffer_late", { min: -f.buffer_min })}</span>;
}

function RouteDetails({ r, label, t }) {
  const roads = r.roads || [];
  return (
    <div className="route-details">
      <h3>{t("open_places_strip")}</h3>
      <CoverageStrip coverage={r.factors.coverage} />

      <h3>{t("why")}</h3>
      <ul className="reasons">
        {r.reasons.map((x) => (
          <li key={x.code} className={`reason-${x.tone}`}>{t(x.code, x.value || {})}</li>
        ))}
      </ul>
      <dl className="factors">
        {Object.entries(r.factors).map(([k, f]) => (
          <div key={k}>
            <dt>{t(`f_${k}`)}</dt>
            <dd>
              <span className="bar"><span style={{ width: `${(f.score ?? 0) * 100}%` }} /></span>
              <ConfidenceChip label={label(f.label)} small />
            </dd>
          </div>
        ))}
      </dl>
      {r.weather_penalty ? <p className="muted small">{t("w_penalty", { n: r.weather_penalty })}</p> : null}

      {r.traffic && (
        <div className="detail-block">
          <div className="row-between">
            <h3>{t("traffic")}</h3>
            <ConfidenceChip label={label(r.traffic.label)} small />
          </div>
          <p>{t(`traffic_${r.traffic.level}`)}{r.traffic.source === "estimate" ? ` · ${t("traffic_estimate")}` : ""}</p>
          {r.traffic.closures > 0 && <p className="late small">{t("traffic_closed", { n: r.traffic.closures })}</p>}
        </div>
      )}

      <div className="detail-block">
        <h3>{t("road_reports")}</h3>
        {r.road_reports?.length ? (
          <ul className="advisories">
            {r.road_reports.map((a, i) => (
              <li key={i}>
                <span>
                  <span className="report-meta">{a.road} · {reportDate(a.published, t)}</span>
                  {a.url ? <button className="link" onClick={() => openUrl(a.url)}>{a.title}</button> : <span>{a.title}</span>}
                </span>
                <ConfidenceChip label={a.label} small />
              </li>
            ))}
          </ul>
        ) : (
          <p className="muted small">{roads.length ? t("no_reports", { roads: roads.join(", ") }) : t("no_road_names")}</p>
        )}
      </div>

      <div className="detail-block">
        <h3>{t("police_on_way")}</h3>
        {r.police_on_route?.length ? (
          <ul className="police-list">
            {r.police_on_route.slice(0, 4).map((p, i) => (
              <li key={i}>
                <span>
                  <strong>{p.name || t("k_police")}</strong>
                  <span className="muted small"> · {t("from_route", { m: metres(p.distance_from_route_m) })}</span>
                </span>
                <span className="row-gap">
                  <button className="btn btn-ghost" onClick={() => call(p.phone || "112")}><IconPhone /> {p.phone ? t("call") : t("call112")}</button>
                  <button className="btn btn-ghost" onClick={() => openUrl(`geo:${p.lat},${p.lon}?q=${p.lat},${p.lon}`)}><IconPin /> {t("directions")}</button>
                </span>
              </li>
            ))}
          </ul>
        ) : <p className="muted small">{t("no_police_on_way")}</p>}
      </div>

      <div className="ai-box">
        <span className="field-label">{t("ai_score")}</span>
        {r.ai && r.ai.safety_score != null ? (
          <>
            <p>{t("ai_safety", { n: r.ai.safety_score })} · {t("ai_feas", { n: r.ai.feasibility_score })}</p>
            {r.ai.note && <p className="muted small">{r.ai.note}</p>}
          </>
        ) : <p className="muted small">{t("ai_off")}</p>}
        <ConfidenceChip label={r.ai?.label || "UNKNOWN"} small />
      </div>
    </div>
  );
}

// Phase 4: shake-for-SOS status for this trip, with one-tap fixes for anything that would stop it working.
function ShakeCard({ shake, onEndTrip, onRefresh, onStart }) {
  const { t } = useT();
  // Settings screens open outside the app; check again when the user comes back
  useEffect(() => {
    const again = () => document.visibilityState === "visible" && onRefresh();
    document.addEventListener("visibilitychange", again);
    return () => document.removeEventListener("visibilitychange", again);
  }, [onRefresh]);

  if (!shake.running) {
    return (
      <section className="panel shake-card off">
        <p className="shake-title">{t("shake_off_trip")}</p>
        {shake.error === "location_permission" && <p className="muted small">{t("shake_needs_location")}</p>}
        <button className="btn btn-ghost" onClick={onStart}>{t("shake_turn_on")}</button>
      </section>
    );
  }
  const fixes = [
    !shake.smsAllowed && { key: "fix_sms", run: async () => { await askPermissions(); onRefresh(); } },
    !shake.notificationsAllowed && { key: "fix_notifications", run: async () => { await askPermissions(); onRefresh(); } },
    !shake.fullScreenAllowed && { key: "fix_fullscreen", run: openFullScreenSettings },
    !shake.batteryUnrestricted && { key: "fix_battery", run: openBatterySettings },
  ].filter(Boolean);
  return (
    <section className="panel shake-card">
      <div className="row-between">
        <p className="shake-title"><span className="shake-dot" aria-hidden="true" /> {t("shake_on_title")}</p>
        <button className="btn btn-text" onClick={onEndTrip}>{t("end_trip")}</button>
      </div>
      <p className="muted small">{t("shake_on_text")}</p>
      {fixes.length > 0 && (
        <ul className="shake-fixes">
          {fixes.map((f) => (
            <li key={f.key}>
              <span className="small">{t(f.key)}</span>
              <button className="btn btn-ghost" onClick={f.run}>{t("allow")}</button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

// How an SOS would get out right now. sim is "ready", "absent" or "other" on Android, unknown in a browser.
function ConnStatus({ online, sim }) {
  const { t } = useT();
  let key, tone;
  if (sim === "absent") { key = online ? "conn_net_only" : "conn_none"; tone = online ? "warn" : "bad"; }
  else if (sim === "ready") { key = online ? "conn_all" : "conn_sms_only"; tone = online ? "good" : "warn"; }
  else { key = online ? "conn_web_online" : "conn_web_offline"; tone = online ? "good" : "warn"; }
  return (
    <div className={`conn conn-${tone}`} role="status">
      <span className="conn-dot" aria-hidden="true" /> <span className="small">{t(key)}</span>
      {tone === "bad" && <button className="btn btn-sos" onClick={() => call("112")}>{t("call112")}</button>}
    </div>
  );
}

// Past the reach-by time: say exactly when contacts get the late alert, so a safe worker can stop it
function LateWarning({ serverTrip, onEndTrip }) {
  const { t } = useT();
  if (!serverTrip?.reach_by || Date.now() < new Date(serverTrip.reach_by).getTime()) return null;
  const at = new Date(new Date(serverTrip.reach_by).getTime() + (serverTrip.late_after_minutes || 15) * 60000);
  const passed = Date.now() >= at.getTime();
  return (
    <div className="late-warn" role="alert">
      <p className="small">{passed ? t("late_sent") : t("late_soon", { time: clock(at.toISOString()) })}</p>
      <button className="btn btn-primary" onClick={onEndTrip}>{t("im_safe")}</button>
    </div>
  );
}

// The server watches the trip, so contacts are alerted even if the SIM is pulled out,
// the phone is broken or switched off.
function SafetyNet({ serverTrip, background, online, sim, onEndTrip }) {
  const { t } = useT();
  const [copied, setCopied] = useState(false);
  if (!serverTrip) {
    return (
      <section className="panel net-card off">
        <ConnStatus online={online} sim={sim} />
        <p className="small">{t(online ? "net_off" : "net_offline")}</p>
      </section>
    );
  }
  const lateAt = serverTrip.reach_by
    ? clock(new Date(new Date(serverTrip.reach_by).getTime() + (serverTrip.late_after_minutes || 15) * 60000).toISOString())
    : null;
  const share = async () => {
    const text = t("net_share_text", { link: serverTrip.link });
    try {
      if (navigator.share) { await navigator.share({ text }); return; }
      await navigator.clipboard.writeText(serverTrip.link);
      setCopied(true);
      setTimeout(() => setCopied(false), 2500);
    } catch { /* cancelled */ }
  };
  return (
    <section className="panel net-card">
      <p className="shake-title"><span className="shake-dot" aria-hidden="true" /> {t("net_on_title")}</p>
      <ConnStatus online={online} sim={sim} />
      <LateWarning serverTrip={serverTrip} onEndTrip={onEndTrip} />
      <ul className="net-list small">
        {lateAt && <li>{t("net_late", { time: lateAt })}</li>}
        <li>{background ? t("net_silent") : t("net_keep_open")}</li>
        {background && <li>{t("net_sim")}</li>}
        {background && <li>{t("net_ble")}</li>}
        <li>{t("net_no_sim")}</li>
      </ul>
      <button className="btn btn-ghost" onClick={share}>{copied ? t("net_copied") : t("net_share")}</button>
    </section>
  );
}

// Phase 3: all routes ranked safest-feasible first. Tap a card to see why.
export default function Routes({ plan, error, online, runPlan, onEdit, shake, shakeOn, onEndTrip, onRefreshShake, onStartShake, serverTrip }) {
  const { t } = useT();
  const [sel, setSel] = useState(0);
  const [, tick] = useState(0);
  const cardRefs = useRef([]);

  // Keep re-planning from the current location while this page is open
  useEffect(() => {
    const id = setInterval(() => runPlan(plan.trip, { quiet: true }), REPLAN_MS);
    const clockId = setInterval(() => tick((n) => n + 1), 30000);
    return () => { clearInterval(id); clearInterval(clockId); };
  }, [plan, runPlan]);

  useEffect(() => { setSel(0); }, [plan.generated_at]);

  // SIM and network can change at any time (SIM pulled out, Wi-Fi lost); check every 20 s on Android
  useEffect(() => {
    if (!shake?.available) return;
    const id = setInterval(onRefreshShake, 20000);
    return () => clearInterval(id);
  }, [shake?.available, onRefreshShake]);

  const pick = (i) => {
    setSel(i);
    requestAnimationFrame(() => cardRefs.current[i]?.scrollIntoView({ behavior: "smooth", block: "start" }));
  };

  const routes = plan.routes || [];
  const label = (l) => aged(l, plan.generated_at, plan.fresh_minutes);
  const age = minutesSince(plan.generated_at);
  const origin = plan.trip?.origin;
  const dest = plan.trip?.destination;
  const stops = (plan.trip?.stops || []).filter(Boolean);

  return (
    <div className="plan routes-page">
      <div className="page-head">
        <h1 className="screen-title">{t("routes_title")}</h1>
        <SirenButton />
      </div>
      <div className="row-between">
        <p className="muted small">{t("updated", { ago: age < 1 ? t("just_now") : t("min_ago", { n: age }) })} · {t("replanning")}</p>
        <button className="btn btn-text" onClick={onEdit}>{t("edit_trip")}</button>
      </div>
      {(!online || error) && <p className="banner">{t(online ? error : "offline_banner")}</p>}
      {shake?.available && shakeOn && (
        <ShakeCard shake={shake} onEndTrip={onEndTrip} onRefresh={onRefreshShake} onStart={onStartShake} />
      )}
      <SafetyNet serverTrip={serverTrip} background={!!shake?.running} online={online} sim={shake?.sim} onEndTrip={onEndTrip} />
      {!(shake?.available && shakeOn && shake.running) && (
        <div className="row-end"><button className="btn btn-ghost" onClick={onEndTrip}>{t("finish_trip")}</button></div>
      )}

      <RouteMap routes={routes} selected={sel} origin={origin} stops={stops} destination={dest} />
      <QuickReport />

      <ol className="route-cards">
        {routes.map((r, i) => {
          const cov = r.factors.coverage;
          const unknown = cov?.value?.unknown_hours || 0;
          const open = i === sel;
          return (
            <li key={`${r.type}-${i}`} ref={(el) => { cardRefs.current[i] = el; }}
              className={`panel route-card${open ? " panel-framed open" : ""}`}>
              <button className="route-card-head" onClick={() => pick(i)} aria-expanded={open}>
                <ScoreRing value={r.reliability} size={open ? 76 : 60} />
                <span className="route-card-meta">
                  {i === 0 && r.feasibility.feasible !== false && <span className="tag">{t("recommended")}</span>}
                  <strong className="route-name">{t(`route_${r.type}`)}</strong>
                  <span>{t("arrive", { time: clock(r.feasibility.arrival) })} · {metres(r.length_m)}</span>
                  <Deadline f={r.feasibility} t={t} />
                </span>
                <ConfidenceChip label={label(r.confidence)} small />
              </button>
              {!open && <CoverageStrip coverage={cov} compact />}
              <p className="card-facts small">
                {cov?.score != null && <span>{t("covered_pct", { pct: Math.round(cov.value.covered_share * 100) })}</span>}
                {unknown > 0 && <span className="unknown-hours">◌ {t("unknown_hours", { n: unknown })}</span>}
                {r.factors.cctv?.score != null && <span>{t("cameras_at", { n: r.factors.cctv.value.count })}</span>}
                {r.factors.street_light?.score != null && <span>{t("lit_pct", { n: r.factors.street_light.value.lighting })}</span>}
                {r.factors.street_light?.value?.dark_reports > 0 && <span className="late">{t("dark_reports", { n: r.factors.street_light.value.dark_reports })}</span>}
              </p>
              {open && <RouteDetails r={r} label={label} t={t} />}
            </li>
          );
        })}
      </ol>

      <section className="panel">
        <h3>{t("book_ride")}</h3>
        <div className="row-gap">
          {origin && dest && bookingLinks(origin, dest).map((b) => (
            <button key={b.name} className="btn btn-ghost" onClick={() => openUrl(b.url)}>{b.name}</button>
          ))}
        </div>
      </section>

      <section className="panel">
        <div className="row-between">
          <h3>{t("weather")}</h3>
          <ConfidenceChip label={label(plan.weather?.label)} small />
        </div>
        <p>{weatherText(plan.weather, t) || t("UNKNOWN_d")}</p>
      </section>

      {plan.advisories?.length > 0 && (
        <section className="panel">
          <h3>{t("closures")}</h3>
          <ul className="advisories">
            {plan.advisories.map((a, i) => (
              <li key={i}>
                <span>
                  <span className="report-meta">{reportDate(a.published, t)}</span>
                  {a.url ? <button className="link" onClick={() => openUrl(a.url)}>{a.title}</button> : <span>{a.title}</span>}
                </span>
                <ConfidenceChip label={a.label} small />
              </li>
            ))}
          </ul>
        </section>
      )}

      <section className="panel legend">
        <h3>{t("labels_title")}</h3>
        {["KNOWN", "PROBABLE", "OUTDATED", "UNKNOWN"].map((l) => (
          <p key={l}><ConfidenceChip label={l} small /> <span className="muted small">{t(`${l}_d`)}</span></p>
        ))}
      </section>
    </div>
  );
}
