import { useEffect, useRef, useState } from "react";
import { useT } from "../i18n";
import { api } from "../api";
import { getLocation } from "../lib/native";
import { IconBack } from "../components/Icons";

const EVERY_MS = 30 * 1000;   // one frame every 30 seconds keeps data use and battery low
const MAX_SIDE = 640;          // frames are shrunk on the phone before sending

function isNight(d = new Date()) {
  const h = d.getHours();
  return h >= 19 || h < 6;
}

function grab(video) {
  const w = video.videoWidth, h = video.videoHeight;
  if (!w || !h) return Promise.resolve(null);
  const k = Math.min(1, MAX_SIDE / Math.max(w, h));
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(w * k);
  canvas.height = Math.round(h * k);
  canvas.getContext("2d").drawImage(video, 0, 0, canvas.width, canvas.height);
  return new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.7));
}

// Rider Eyes: a delivery rider's phone, mounted facing the road, measures how lit and busy each
// street is at night. Only the scores leave the phone's memory on the server; images are never kept.
export default function RiderEyes({ onBack, online }) {
  const { t } = useT();
  const videoRef = useRef(null);
  const streamRef = useRef(null);
  const timerRef = useRef(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState(null);
  const [last, setLast] = useState(null);
  const [sent, setSent] = useState(0);

  const stop = () => {
    clearInterval(timerRef.current);
    streamRef.current?.getTracks().forEach((tr) => tr.stop());
    streamRef.current = null;
    setRunning(false);
  };
  useEffect(() => stop, []);

  const sendOne = async () => {
    const video = videoRef.current;
    if (!video) return;
    const [blob, here] = await Promise.all([grab(video), getLocation()]);
    if (!blob) return;
    if (!here) { setError("re_no_location"); return; }
    try {
      const res = await api.riderFrame(blob, { lat: here.lat, lon: here.lon, capturedAt: new Date().toISOString() });
      setLast(res);
      setSent((n) => n + 1);
      setError(null);
    } catch {
      setError("re_send_failed");
    }
  };

  const start = async () => {
    setError(null);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: { ideal: "environment" }, width: { ideal: 1280 } }, audio: false,
      });
      streamRef.current = stream;
      videoRef.current.srcObject = stream;
      await videoRef.current.play();
      setRunning(true);
      setTimeout(sendOne, 2000);
      timerRef.current = setInterval(sendOne, EVERY_MS);
    } catch {
      setError("re_camera_denied");
    }
  };

  return (
    <div className="rider-eyes">
      <div className="row-start">
        <button className="icon-btn" onClick={() => { stop(); onBack(); }} aria-label={t("close")}><IconBack /></button>
        <h1 className="screen-title">{t("re_title")}</h1>
      </div>
      <p className="muted">{t("re_sub")}</p>

      <div className={`re-video${running ? " on" : ""}`}>
        <video ref={videoRef} playsInline muted />
        {!running && <span className="re-video-hint">{t("re_mount")}</span>}
      </div>

      {!isNight() && <p className="banner small">{t("re_daytime")}</p>}
      {!online && <p className="banner small">{t("offline_banner")}</p>}
      {error && <p className="late small" role="alert">{t(error)}</p>}

      {running ? (
        <button className="btn btn-ghost btn-block" onClick={stop}>{t("re_stop")}</button>
      ) : (
        <button className="btn btn-primary btn-block" onClick={start}>{t("re_start")}</button>
      )}

      <section className="panel">
        <div className="row-between">
          <h3>{t("re_last")}</h3>
          <span className="muted small">{t("re_sent", { n: sent })}</span>
        </div>
        {last ? (
          <>
            <p className="re-score"><strong>{last.lighting_score}</strong>/100 · {t(`re_v_${last.verdict}`)}</p>
            <p className="muted small">{last.night ? t("re_counts") : t("re_not_counted")}</p>
          </>
        ) : <p className="muted small">{t("re_none_yet")}</p>}
      </section>

      <section className="panel">
        <h3>{t("re_privacy_title")}</h3>
        <ul className="small re-privacy">
          <li>{t("re_privacy_1")}</li>
          <li>{t("re_privacy_2")}</li>
          <li>{t("re_privacy_3")}</li>
        </ul>
      </section>
    </div>
  );
}
