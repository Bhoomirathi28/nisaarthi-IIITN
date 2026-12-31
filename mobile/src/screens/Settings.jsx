import { shakeAvailable } from "../lib/shakeSos";
import { useState } from "react";
import { LANGS, useT } from "../i18n";
import { defaultApiBase } from "../api";
import { IconBack } from "../components/Icons";

export default function Settings({ lang, setLang, settings, setSettings, onBack, onRiderEyes }) {
  const { t } = useT();
  const [server, setServer] = useState(settings.server);
  const [saved, setSaved] = useState(false);

  return (
    <div className="settings">
      <div className="row-start">
        <button className="icon-btn" onClick={onBack} aria-label={t("close")}><IconBack /></button>
        <h1 className="screen-title">{t("settings")}</h1>
      </div>

      <fieldset className="segmented">
        <legend className="field-label">{t("language")}</legend>
        {LANGS.map((l) => (
          <label key={l.code} className={lang === l.code ? "on" : ""} lang={l.code}>
            <input type="radio" name="lang" checked={lang === l.code} onChange={() => setLang(l.code)} />
            {l.name}
          </label>
        ))}
      </fieldset>

      <fieldset className="segmented">
        <legend className="field-label">{t("look")}</legend>
        {[["nisaarthi", "look_nisaarthi"], ["classic", "look_classic"]].map(([id, key]) => (
          <label key={id} className={(settings.theme || "nisaarthi") === id ? "on" : ""}>
            <input type="radio" name="theme" checked={(settings.theme || "nisaarthi") === id}
              onChange={() => setSettings({ ...settings, theme: id })} />
            {t(key)}
          </label>
        ))}
      </fieldset>
      <p className="muted small">{t("look_hint")}</p>

      <div className="panel form">
        <label className="switch">
          <span>{t("shake_setting")}</span>
          <input type="checkbox" checked={settings.shake}
            onChange={(e) => setSettings({ ...settings, shake: e.target.checked })} />
        </label>
        {settings.shake && (
          <fieldset className="segmented">
            <legend className="field-label">{t("shake_sensitivity")}</legend>
            {["low", "normal", "high"].map((lvl) => (
              <label key={lvl} className={(settings.sensitivity || "normal") === lvl ? "on" : ""}>
                <input type="radio" name="sensitivity" checked={(settings.sensitivity || "normal") === lvl}
                  onChange={() => setSettings({ ...settings, sensitivity: lvl })} />
                {t(`sens_${lvl}`)}
              </label>
            ))}
            <p className="muted small sens-hint">{t("shake_sensitivity_hint")}</p>
          </fieldset>
        )}
        <label className="switch">
          <span>{t("siren_setting")}</span>
          <input type="checkbox" checked={settings.sirenAuto}
            onChange={(e) => setSettings({ ...settings, sirenAuto: e.target.checked })} />
        </label>
        {shakeAvailable && (
          <>
            <label className="switch">
              <span>{t("relay_setting")}</span>
              <input type="checkbox" checked={settings.relay !== false}
                onChange={(e) => setSettings({ ...settings, relay: e.target.checked })} />
            </label>
            <p className="muted small">{t("relay_setting_hint")}</p>
          </>
        )}
      </div>

      <div className="panel">
        <h3>{t("re_title")}</h3>
        <p className="muted small">{t("re_settings_sub")}</p>
        <button className="btn btn-ghost" onClick={onRiderEyes}>{t("re_open")}</button>
      </div>

      <div className="panel form">
        <label>
          <span className="field-label">{t("server")}</span>
          <input value={server} placeholder={defaultApiBase} onChange={(e) => { setServer(e.target.value); setSaved(false); }}
            inputMode="url" autoCapitalize="off" />
        </label>
        <button className="btn btn-ghost" onClick={() => { setSettings({ ...settings, server: server.trim() }); setSaved(true); }}>
          {saved ? t("saved") : t("save")}
        </button>
      </div>
    </div>
  );
}
