import { useMemo, useState } from "react";
import { useT } from "../i18n";
import { send } from "../lib/outbox";

const PLACE_KINDS = new Set(["shop", "food", "pharmacy", "fuel", "atm", "transport"]);
const STRETCHES = [
  { key: "start", at: 0.15 },
  { key: "middle", at: 0.5 },
  { key: "end", at: 0.85 },
];

function pointAt(coords, frac) {
  if (!coords?.length) return null;
  const i = Math.min(coords.length - 1, Math.round(frac * (coords.length - 1)));
  return { lat: coords[i][0], lon: coords[i][1] };
}

// After a trip: how did it go, which places were really open or closed, which stretch was dark.
// Corrections are shared, so the next worker on this road gets a better score.
export default function FeedbackSheet({ plan, onClose }) {
  const { t } = useT();
  const route = plan?.routes?.[0];
  const places = useMemo(() => (route?.places || [])
    .filter((p) => PLACE_KINDS.has(p.kind) && p.distance_from_route_m <= 150 && p.id)
    .slice(0, 6), [route]);
  const [rating, setRating] = useState(0);
  const [placeMarks, setPlaceMarks] = useState({});   // id -> "place_open" | "place_closed"
  const [dark, setDark] = useState({});                 // stretch key -> "dark" | "lit"
  const [comment, setComment] = useState("");
  const [state, setState] = useState("form");           // form | sending | sent | queued | rejected

  const markPlace = (id, kind) => setPlaceMarks((m) => ({ ...m, [id]: m[id] === kind ? undefined : kind }));
  const markStretch = (key, kind) => setDark((m) => ({ ...m, [key]: m[key] === kind ? undefined : kind }));

  const submit = async () => {
    const reports = [];
    for (const p of places) {
      if (placeMarks[p.id]) reports.push({ kind: placeMarks[p.id], place_id: p.id, place_name: p.name || null, lat: p.lat, lon: p.lon });
    }
    for (const s of STRETCHES) {
      const pt = dark[s.key] && pointAt(route?.coords, s.at);
      if (pt) reports.push({ kind: dark[s.key], ...pt });
    }
    setState("sending");
    const res = await send("feedback", {
      rating: rating || null, mode: plan?.mode || null, comment: comment.trim() || null, reports,
    });
    setState(res);
  };

  return (
    <div className="sheet-backdrop" role="dialog" aria-modal="true" aria-labelledby="fb-title">
      <section className="panel sheet">
        {state === "sent" || state === "queued" ? (
          <>
            <h2 id="fb-title">{t("fb_thanks")}</h2>
            <p className="muted">{state === "sent" ? t("fb_thanks_sub") : t("fb_queued")}</p>
            <button className="btn btn-primary" onClick={onClose}>{t("close")}</button>
          </>
        ) : (
          <>
            <h2 id="fb-title">{t("fb_title")}</h2>
            <p className="muted small">{t("fb_sub")}</p>

            <div className="stars" role="radiogroup" aria-label={t("fb_rating")}>
              {[1, 2, 3, 4, 5].map((n) => (
                <button key={n} role="radio" aria-checked={rating === n} aria-label={t("fb_star", { n })}
                  className={`star${n <= rating ? " on" : ""}`} onClick={() => setRating(n)}>★</button>
              ))}
            </div>

            {places.length > 0 && (
              <>
                <h3>{t("fb_places")}</h3>
                <ul className="fb-places">
                  {places.map((p) => (
                    <li key={p.id}>
                      <span className="fb-place-name">{p.name || t(`k_${p.kind}`)}</span>
                      <span className="row-gap">
                        <button className={`chip-btn${placeMarks[p.id] === "place_open" ? " on good" : ""}`}
                          onClick={() => markPlace(p.id, "place_open")}>{t("fb_was_open")}</button>
                        <button className={`chip-btn${placeMarks[p.id] === "place_closed" ? " on bad" : ""}`}
                          onClick={() => markPlace(p.id, "place_closed")}>{t("fb_was_closed")}</button>
                      </span>
                    </li>
                  ))}
                </ul>
              </>
            )}

            <h3>{t("fb_light")}</h3>
            <ul className="fb-places">
              {STRETCHES.map((s) => (
                <li key={s.key}>
                  <span className="fb-place-name">{t(`fb_stretch_${s.key}`)}</span>
                  <span className="row-gap">
                    <button className={`chip-btn${dark[s.key] === "lit" ? " on good" : ""}`}
                      onClick={() => markStretch(s.key, "lit")}>{t("fb_lit")}</button>
                    <button className={`chip-btn${dark[s.key] === "dark" ? " on bad" : ""}`}
                      onClick={() => markStretch(s.key, "dark")}>{t("fb_dark")}</button>
                  </span>
                </li>
              ))}
            </ul>

            <label className="fb-comment">
              <span className="field-label">{t("fb_comment")}</span>
              <textarea value={comment} maxLength={300} rows={2} onChange={(e) => setComment(e.target.value)} />
            </label>
            {state === "rejected" && <p className="late small">{t("fb_rejected")}</p>}
            <div className="row-between">
              <button className="btn btn-text" onClick={onClose}>{t("fb_skip")}</button>
              <button className="btn btn-primary" disabled={state === "sending"} onClick={submit}>
                {state === "sending" ? t("fb_sending") : t("fb_send")}
              </button>
            </div>
            <p className="muted small">{t("fb_privacy")}</p>
          </>
        )}
      </section>
    </div>
  );
}
