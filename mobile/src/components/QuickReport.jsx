import { useState } from "react";
import { useT } from "../i18n";
import { getLocation } from "../lib/native";
import { send } from "../lib/outbox";

// One tap during a trip: "dark here" or "well lit here", at the worker's current location.
export default function QuickReport() {
  const { t } = useT();
  const [msg, setMsg] = useState(null);

  const report = async (kind) => {
    setMsg("qr_locating");
    const here = await getLocation();
    if (!here) { setMsg("qr_no_location"); return; }
    const res = await send("report", { kind, lat: here.lat, lon: here.lon });
    setMsg(res === "sent" ? "qr_sent" : res === "queued" ? "qr_queued" : "fb_rejected");
    setTimeout(() => setMsg(null), 4000);
  };

  return (
    <section className="panel quick-report">
      <p className="small"><strong>{t("qr_title")}</strong> <span className="muted">{t("qr_sub")}</span></p>
      <div className="row-gap">
        <button className="btn btn-ghost" onClick={() => report("dark")}>🌑 {t("qr_dark")}</button>
        <button className="btn btn-ghost" onClick={() => report("lit")}>💡 {t("qr_lit")}</button>
      </div>
      {msg && <p className="muted small" role="status">{t(msg)}</p>}
    </section>
  );
}
