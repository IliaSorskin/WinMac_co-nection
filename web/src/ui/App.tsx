import React, { useEffect, useState } from "react";
import { api, setCsrf } from "../lib/api";
import { CallController } from "../lib/call";
import { CallView, patientUrl, useCall } from "./Call";
import { DevChoice, DeviceForm } from "./Devices";

type Screen =
  | { k: "loading" }
  | { k: "doctor-login"; error?: string }
  | { k: "doctor-home"; error?: string }
  | { k: "patient-join"; error?: string }
  | { k: "call"; c: CallController }
  | { k: "fatal"; message: string };

const emptyDev: DevChoice = { camDevice: "", micDevice: "", outDevice: "", micFile: null };
// В демонстрации окно врача открывается с тестовой камерой: одну веб-камеру нельзя открыть в двух окнах.
const initialDev: DevChoice = new URLSearchParams(location.search).get("dev") === "synthetic"
  ? { ...emptyDev, camDevice: "synthetic:camera" } : emptyDev;

export function App() {
  const [cfg, setCfg] = useState<any>(null);
  const [screen, setScreen] = useState<Screen>({ k: "loading" });
  const [dev, setDev] = useState<DevChoice>(initialDev);
  const isDoctorPage = location.pathname.startsWith("/doctor");

  useEffect(() => {
    (async () => {
      let conf: any;
      try {
        conf = await api("GET", "/api/v1/config");
      } catch (e: any) {
        return setScreen({ k: "fatal", message: e.message });
      }
      (window as any).__svyazConfig = conf;
      setCfg(conf);
      if (!window.isSecureContext) {
        return setScreen({ k: "fatal", message: "Страница открыта без защищённого соединения: камера и микрофон недоступны. Откройте адрес https:// из окна врача и установите доверие к сертификату по инструкции." });
      }
      // одноразовый секрет врача из адреса запуска: сразу убрать из адресной строки
      const m = location.hash.match(/k=([\w-]+)/);
      if (m) {
        history.replaceState(null, "", location.pathname + location.search);
        try {
          const r = await api("POST", "/api/v1/doctor/session", { secret: m[1] });
          setCsrf(r.csrf);
          return setScreen({ k: "doctor-home" });
        } catch (e: any) {
          return setScreen({ k: "doctor-login", error: e.message });
        }
      }
      try {
        const sess = await api("GET", "/api/v1/session");
        setCsrf(sess.csrf);
        if (sess.room_id) return enterCall(sess.role, sess.room_id, conf, emptyDev);
        if (sess.role === "doctor") return setScreen({ k: "doctor-home" });
      } catch {}
      setScreen(isDoctorPage ? { k: "doctor-login" } : { k: "patient-join" });
    })();
  }, []);

  function enterCall(role: "doctor" | "patient", roomId: string, conf: any, d: DevChoice) {
    const c = new CallController(role, roomId, conf, { camDevice: d.camDevice, micDevice: d.micDevice, outDevice: d.outDevice, micFile: d.micFile });
    (window as any).__svyazCall = c; // для нагрузочного стенда и отладки
    c.start();
    setScreen({ k: "call", c });
  }

  if (screen.k === "loading") return <div className="center"><p>Загрузка…</p></div>;
  if (screen.k === "fatal") return <div className="center"><div className="card"><h1>Связь</h1><p className="err">{screen.message}</p></div></div>;
  if (screen.k === "call") return <CallScreen c={screen.c} onAgain={() => location.assign(screen.c.s.role === "doctor" ? "/doctor" : "/join")} />;

  if (screen.k === "doctor-login") return <DoctorLogin error={screen.error} onDone={() => setScreen({ k: "doctor-home" })} />;

  if (screen.k === "doctor-home")
    return (
      <div className="center">
        <div className="card wide">
          <h1>Связь · врач</h1>
          <DeviceForm value={dev} onChange={setDev} testSources={!!cfg?.test_sources} />
          {screen.error && <p className="err">{screen.error}</p>}
          <SpeechInfo cfg={cfg} />
          <button className="btn primary big" onClick={async () => {
            try {
              const r = await api("POST", "/api/v1/rooms", {});
              enterCall("doctor", r.room_id, cfg, dev);
            } catch (e: any) {
              setScreen({ k: "doctor-home", error: e.message });
            }
          }}>Создать комнату</button>
        </div>
      </div>
    );

  return <PatientJoin cfg={cfg} dev={dev} setDev={setDev} error={screen.error}
    onJoined={(roomId) => enterCall("patient", roomId, cfg, dev)} />;
}

function SpeechInfo({ cfg }: { cfg: any }) {
  const sp = cfg?.speech;
  if (!sp) return null;
  return (
    <ul className="status-list">
      <li className={sp.asr === "ready" ? "good" : "bad"}>Распознавание речи: {sp.asr === "ready" ? "готово" : sp.asr === "loading" ? "загружается" : "недоступно"}</li>
      <li className={sp.anonymizer === "ready" ? "good" : "bad"}>Очистка (Ollama): {sp.anonymizer === "ready" ? "готова" : "недоступна"}</li>
      <li className={cfg.face_available ? "good" : "bad"}>Модель анализа лица: {cfg.face_available ? "установлена" : "не установлена"}</li>
      {sp.reason && <li className="muted">{sp.reason}. Звонок и чат работают без этих функций.</li>}
    </ul>
  );
}

function DoctorLogin({ error, onDone }: { error?: string; onDone: () => void }) {
  const [secret, setSecret] = useState("");
  const [err, setErr] = useState(error || "");
  return (
    <div className="center">
      <form className="card" onSubmit={async (e) => {
        e.preventDefault();
        try {
          const r = await api("POST", "/api/v1/doctor/session", { secret: secret.trim() });
          setCsrf(r.csrf);
          onDone();
        } catch (ex: any) {
          setErr(ex.message);
        }
      }}>
        <h1>Связь · вход врача</h1>
        <p>Окно врача открывается командой запуска автоматически. Если вы открыли страницу вручную, введите одноразовый секрет из окна терминала.</p>
        <label>Секрет врача<input type="password" autoComplete="off" value={secret} onChange={(e) => setSecret(e.target.value)} /></label>
        {err && <p className="err">{err}</p>}
        <button className="btn primary" type="submit" disabled={!secret.trim()}>Войти</button>
        <p className="muted">Пациенту нужна страница <a href="/join">{patientUrl()}</a>.</p>
      </form>
    </div>
  );
}

function PatientJoin({ cfg, dev, setDev, error, onJoined }: { cfg: any; dev: DevChoice; setDev: (d: DevChoice) => void; error?: string; onJoined: (roomId: string) => void }) {
  const [code, setCode] = useState("");
  const [err, setErr] = useState(error || "");
  const [busy, setBusy] = useState(false);
  return (
    <div className="center">
      <form className="card wide" onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        setErr("");
        try {
          const r = await api("POST", "/api/v1/join", { code });
          setCsrf(r.csrf);
          onJoined(r.room_id);
        } catch (ex: any) {
          setErr(ex.message);
        } finally {
          setBusy(false);
        }
      }}>
        <h1>Связь · вход пациента</h1>
        <label>Код комнаты от врача
          <input className="code-input" value={code} maxLength={12} autoFocus inputMode="text" autoComplete="off"
            onChange={(e) => setCode(e.target.value)} placeholder="Например, 3FA9C1" aria-describedby="code-hint" />
        </label>
        <p id="code-hint" className="muted">6 символов: цифры 0–9 и буквы A–F. Регистр не важен.</p>
        <DeviceForm value={dev} onChange={setDev} testSources={!!cfg?.test_sources} />
        {err && <p className="err" role="alert">{err}</p>}
        <button className="btn primary big" type="submit" disabled={busy || !code.trim()}>{err ? "Повторить" : "Войти"}</button>
      </form>
    </div>
  );
}

function CallScreen({ c, onAgain }: { c: CallController; onAgain: () => void }) {
  const s = useCall(c);
  if (!s.ended) return <CallView c={c} />;
  return (
    <div className="center">
      <div className="card">
        <h1>Консультация завершена</h1>
        <p>{s.ended.reason}</p>
        {s.role === "doctor" && s.segments.length > 0 && (
          <>
            <p className="muted">Очищенный транскрипт хранится только в памяти этой вкладки до нового входа или её закрытия.</p>
            <button className="btn primary" onClick={() => c.exportTranscript()}>Скачать транскрипт (TXT)</button>
          </>
        )}
        <button className="btn" onClick={onAgain}>{s.role === "doctor" ? "Новая комната" : "Войти снова"}</button>
      </div>
    </div>
  );
}
