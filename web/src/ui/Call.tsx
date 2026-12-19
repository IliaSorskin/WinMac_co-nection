import React, { useEffect, useRef, useState } from "react";
import type { CallController, CallState, ChatMsg } from "../lib/call";
import { drawOverlay, faceCaption } from "../face/overlay";
import { DevicePicker } from "./Devices";

export function useCall(c: CallController): CallState {
  const [s, setS] = useState(c.s);
  useEffect(() => c.on("change", setS), [c]);
  const [, force] = useState(0);
  useEffect(() => c.on("tick", () => force((x) => x + 1)), [c]);
  return s;
}

const fmtClock = (ms: number) => {
  const s = Math.max(0, Math.floor(ms / 1000));
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
};

// ---------------------------------------------------------------- видео
function VideoTile(props: {
  title: string; stream: MediaStream | null; mirror: boolean; muted: boolean; sinkId?: string;
  placeholder: string; synthetic?: boolean; onVideo?: (v: HTMLVideoElement) => void;
  overlay?: () => { data: any; stale: boolean } | null; contour: boolean; caption?: string; badge?: string;
}) {
  const vref = useRef<HTMLVideoElement>(null);
  const cref = useRef<HTMLCanvasElement>(null);
  const [stale, setStale] = useState(false);
  const hasVideo = !!props.stream && props.stream.getVideoTracks().some((t) => t.readyState === "live" && !t.muted);
  useEffect(() => {
    const v = vref.current!;
    if (v.srcObject !== props.stream) v.srcObject = props.stream;
    if (props.stream) v.play().catch(() => {});
    props.onVideo?.(v);
  }, [props.stream]);
  useEffect(() => {
    const v: any = vref.current;
    if (props.sinkId !== undefined && v?.setSinkId) v.setSinkId(props.sinkId).catch(() => {});
  }, [props.sinkId]);
  const opts = useRef(props);
  opts.current = props;
  useEffect(() => {
    let raf = 0;
    const loop = () => {
      const v = vref.current, c = cref.current, p = opts.current;
      if (v && c) {
        const o = p.overlay ? p.overlay() : null;
        drawOverlay(c, v, o?.data || null, { mirror: p.mirror, contour: p.contour });
        const st = !!o?.stale;
        setStale((x) => (x !== st ? st : x));
      }
      raf = requestAnimationFrame(loop);
    };
    raf = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(raf);
  }, []);
  // при отключении камеры немедленно убрать последний кадр
  const [live, setLive] = useState(hasVideo);
  useEffect(() => {
    const t = props.stream?.getVideoTracks()[0];
    const upd = () => setLive(!!t && t.readyState === "live" && !t.muted);
    upd();
    if (!t) return;
    t.addEventListener("mute", upd);
    t.addEventListener("unmute", upd);
    t.addEventListener("ended", upd);
    const iv = setInterval(upd, 500);
    return () => {
      t.removeEventListener("mute", upd);
      t.removeEventListener("unmute", upd);
      t.removeEventListener("ended", upd);
      clearInterval(iv);
    };
  }, [props.stream]);
  return (
    <figure className="tile" aria-label={props.title}>
      <div className="tile-media">
        <video ref={vref} autoPlay playsInline muted={props.muted} className={props.mirror ? "mirror" : ""}
          style={{ visibility: live ? "visible" : "hidden" }} />
        <canvas ref={cref} className="overlay" aria-hidden="true" style={{ visibility: live ? "visible" : "hidden" }} />
        {!live && <div className="placeholder">{props.placeholder}</div>}
        {props.synthetic && <span className="badge warn">ТЕСТОВЫЙ ИСТОЧНИК</span>}
        {props.badge && <span className="badge">{props.badge}</span>}
      </div>
      <figcaption>
        <strong>{props.title}</strong>
        {props.caption !== undefined && <span className="caption" aria-live="polite">{stale ? "Данные устарели" : props.caption}</span>}
      </figcaption>
    </figure>
  );
}

// ---------------------------------------------------------------- чат
function ChatPanel({ c, s }: { c: CallController; s: CallState }) {
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  useEffect(() => c.on("draft.clear", () => setDraft("")), [c]);
  useEffect(() => {
    listRef.current?.scrollTo(0, listRef.current.scrollHeight);
  }, [s.chat.length]);
  const bytes = new TextEncoder().encode(draft).length;
  const max = s.limits.max_text_bytes || 4000;
  const canSend = s.paired && draft.trim().length > 0 && bytes <= max && !sending;
  const send = async () => {
    if (!canSend) return;
    setSending(true);
    const ok = await c.sendText(draft);
    setSending(false);
    if (ok) setDraft("");
  };
  return (
    <section className="chat" aria-label="Чат">
      <div className="messages" ref={listRef} role="log" aria-live="polite">
        {!s.paired && <p className="muted">Сообщения можно отправлять после подключения собеседника.</p>}
        {s.chat.map((m) => <ChatItem key={m.key} m={m} c={c} role={s.role} />)}
      </div>
      <p className="hint">Сообщения и вложения чата не проходят автоматическую очистку персональных данных.</p>
      <div className="composer">
        <textarea value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="Сообщение… (Enter — отправить, Shift+Enter — новая строка)"
          aria-label="Текст сообщения" rows={2}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              send();
            }
          }} />
        <div className="composer-row">
          <span className={bytes > max ? "err" : "muted"}>{bytes} / {max} байт</span>
          <input ref={fileRef} type="file" hidden accept=".jpg,.jpeg,.png,.gif,.webp,.bmp,.heic,.heif,image/*"
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) c.sendImage(f);
              e.target.value = "";
            }} />
          <button className="btn" disabled={!s.paired} onClick={() => fileRef.current?.click()}>Изображение…</button>
          <button className="btn primary" disabled={!canSend} onClick={send}>Отправить</button>
        </div>
      </div>
    </section>
  );
}

function ChatItem({ m, c, role }: { m: ChatMsg; c: CallController; role: string }) {
  const who = m.author === "doctor" ? "Врач" : "Пациент";
  const time = new Date(m.ts).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
  const status = m.status === "sending" ? "отправляется…" : m.status === "error" ? "не доставлено" : "доставлено";
  return (
    <div className={"msg " + (m.author === role ? "mine" : "theirs")}>
      <div className="meta">{who} · {time}{m.author === role && <> · <span className={m.status === "error" ? "err" : ""}>{status}</span></>}</div>
      {m.kind === "text" && <div className="text">{m.text}</div>}
      {m.kind === "image" && (
        <div className="image">
          {m.blobUrl ? <img src={m.blobUrl} alt={"Изображение " + (m.file?.name || "")} /> :
            <div className="file-card">{m.file?.name || "Изображение"} · {((m.file?.size || 0) / 1024).toFixed(0)} КиБ
              {m.file && !m.file.preview && m.status === "sent" && <div className="muted">Предпросмотр формата не поддерживается браузером</div>}</div>}
          {m.status === "sending" && <div className="progress"><div style={{ width: `${Math.round((m.progress || 0) * 100)}%` }} />
            <button className="link" onClick={() => c.cancelUpload(m)}>Отменить</button></div>}
          {m.status === "sent" && m.file?.file_id && <button className="link" onClick={() => c.downloadImage(m)}>Скачать</button>}
        </div>
      )}
      {m.error && <div className="err">{m.error}</div>}
    </div>
  );
}

// ---------------------------------------------------------------- транскрипт
function TranscriptPanel({ c, s }: { c: CallController; s: CallState }) {
  const t = s.transcript;
  const listRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    listRef.current?.scrollTo(0, listRef.current.scrollHeight);
  }, [s.segments.length]);
  const items = [
    ...s.segments.map((g) => ({ k: "s" + g.segment_id, t: g.start_ms, g })),
    ...s.gaps.map((g, i) => ({ k: "g" + i, t: g.start_ms, gap: g })),
  ].sort((a, b) => a.t - b.t);
  const statusText: Record<string, string> = {
    off: "Транскрибация выключена", awaiting_consent: s.role === "doctor" ? "Ожидается согласие пациента" : "Врач запросил транскрибацию",
    active: "Идёт транскрибация обеих дорожек", unavailable: "Распознавание недоступно: " + (t.reason || s.speech?.reason || ""),
  };
  return (
    <section className="transcript" aria-label="Транскрипт">
      <div className={"tstatus " + t.status}>{statusText[t.status] || t.status}{t.synthetic && " · ТЕСТОВЫЕ МОДЕЛИ"}</div>
      <div className="controls-row">
        {s.role === "doctor" && (t.status === "off" || t.status === "unavailable") && <button className="btn primary" disabled={!s.paired} onClick={() => c.requestTranscript()}>Включить транскрибацию</button>}
        {s.role === "doctor" && (t.status === "active" || t.status === "awaiting_consent") && <button className="btn" onClick={() => c.stopTranscript()}>Остановить</button>}
        {s.role === "patient" && t.status === "active" && <button className="btn" onClick={() => c.consentTranscript(false)}>Отозвать согласие</button>}
        {s.role === "doctor" && <button className="btn" disabled={!s.segments.length} onClick={() => c.exportTranscript()}>Скачать TXT</button>}
      </div>
      <p className="hint">Реплики получены автоматическим распознаванием и очисткой: возможны ошибки распознавания и пропуски при очистке.</p>
      <div className="segments" ref={listRef} role="log" aria-live="polite">
        {items.map((it: any) => it.g ? (
          <div key={it.k} className={"seg " + it.g.role}>
            <span className="seg-time">{fmtClock(it.g.start_ms)}–{fmtClock(it.g.end_ms)}</span>
            <span className="seg-role">{it.g.role === "doctor" ? "Врач" : "Пациент"}</span>
            {it.g.gap_before && <span className="seg-gap">пропуск звука</span>}
            {it.g.hidden ? <span className="muted">Фрагмент скрыт: не удалось выполнить очистку</span> : <span className="seg-text">{it.g.text}</span>}
          </div>
        ) : (
          <div key={it.k} className="seg gap">{fmtClock(it.gap.start_ms)} · {it.gap.role === "doctor" ? "Врач" : "Пациент"}: пропуск — обработка не успевала</div>
        ))}
      </div>
    </section>
  );
}

// ---------------------------------------------------------------- звонок
export function CallView({ c }: { c: CallController }) {
  const s = useCall(c);
  const [tab, setTab] = useState<"chat" | "transcript">("chat");
  const [panelW, setPanelW] = useState(380);
  const [drawer, setDrawer] = useState(false);
  const [showDevices, setShowDevices] = useState(false);
  const isDoctor = s.role === "doctor";
  const left = Math.max(0, s.expiresAt - Date.now());
  const partner = isDoctor ? "Пациент" : "Врач";
  const conn = !s.connOnline ? "Нет связи с сервисом, переподключение…" : !s.paired ? "Ожидание пациента" :
    !s.partnerOnline ? `${partner} не на связи` : s.rtcState === "connected" ? "Соединение установлено" :
    s.rtcState === "failed" ? "Медиасоединение не установлено: проверьте сеть (чат доступен)" : "Установка соединения…";
  const patientFace = () => (isDoctor ? overlayDoctor : overlayPatient)();
  const overlayDoctor = () => {
    if (!s.showOverlay || !s.face.consent) return null;
    const r = c.faceSync.pick(c.ch.serverNow());
    const ok = r.data && (r.data.status === "ok" || r.data.status === "calibrating") ? r.data : null;
    return { data: ok, stale: r.stale };
  };
  const overlayPatient = () => {
    const u: any = s.face.caption;
    if (!s.showOverlay || !u || !(u.status === "ok" || u.status === "calibrating")) return null;
    return { data: u, stale: false };
  };
  const doctorCaptionData = () => {
    const r = c.faceSync.pick(c.ch.serverNow());
    return r.latest;
  };
  const faceText = !s.face.consent ? (s.face.requested ? "Врач запросил анализ камеры" : "Анализ камеры выключен")
    : isDoctor ? (s.face.remoteStatus === "unavailable" ? "Анализ лица недоступен у пациента" : faceCaption(doctorCaptionData()) || "Ожидание данных анализа…")
    : faceCaption(s.face.caption);

  const patientTile = (
    <VideoTile key="p" title={isDoctor ? "Пациент" : "Вы (пациент)"} stream={isDoctor ? s.remoteStream : s.localStream}
      mirror={!isDoctor} muted={isDoctor ? !s.soundOn : true} sinkId={isDoctor ? s.outDevice : undefined}
      placeholder={isDoctor ? (s.paired ? (s.partnerMedia.camera ? "Подключение видео…" : "Камера пациента выключена") : "Пациент ещё не подключился") : "Камера выключена"}
      synthetic={!isDoctor && s.localSynthetic} onVideo={(v) => { if (!isDoctor) c.localVideoEl = v; }}
      overlay={patientFace} contour={s.showContour} caption={faceText}
      badge={isDoctor && s.paired && !s.partnerMedia.mic ? "микрофон выключен" : undefined} />
  );
  const doctorTile = (
    <VideoTile key="d" title={isDoctor ? "Вы (врач)" : "Врач"} stream={isDoctor ? s.localStream : s.remoteStream}
      mirror={isDoctor} muted={isDoctor ? true : !s.soundOn} sinkId={isDoctor ? undefined : s.outDevice}
      placeholder={isDoctor ? "Камера выключена" : s.partnerMedia.camera ? "Подключение видео…" : "Камера врача выключена"}
      synthetic={isDoctor && s.localSynthetic} contour={false}
      badge={!isDoctor && !s.partnerMedia.mic ? "микрофон выключен" : undefined} />
  );

  return (
    <div className="call">
      <header className="topbar">
        <div className="brand">Связь</div>
        <div className="info">
          {isDoctor && s.code && <span className="code">Код: <b>{s.code}</b> <button className="link" onClick={() => navigator.clipboard?.writeText(s.code!)}>копировать</button></span>}
          {isDoctor && <span className="addr">Адрес пациента: <b>{patientUrl()}</b> <button className="link" onClick={() => navigator.clipboard?.writeText(patientUrl())}>копировать</button></span>}
          <span className="timer" title="Оставшееся время комнаты">⏱ {fmtClock(left)}</span>
          <span className={"conn " + (s.rtcState === "connected" && s.connOnline ? "good" : "bad")} role="status">{conn}</span>
          {s.transcript.status === "active" && <span className="rec" role="status">● Транскрибация</span>}
          {s.face.consent && <span className="rec face" role="status">● Анализ камеры</span>}
        </div>
        <button className="btn drawer-toggle" onClick={() => setDrawer(!drawer)} aria-expanded={drawer}>Панель</button>
      </header>
      {s.warning && <div className="banner warn" role="alert">{s.warning}</div>}
      {s.notice && <div className="banner" role="status">{s.notice} <button className="link" onClick={() => c.set({ notice: "" })}>скрыть</button></div>}
      {s.consentPrompt && (
        <div className="modal" role="dialog" aria-modal="true" aria-labelledby="consent-title">
          <div className="modal-body">
            <h2 id="consent-title">Врач просит включить транскрибацию</h2>
            <p>Пока идёт транскрибация, звук вашего микрофона дополнительно передаётся на компьютер врача. Там его распознаёт локальная модель, а из текста автоматически удаляются имена, адреса, телефоны, номера документов и даты рождения. Обе стороны видят только очищенный текст. Записи звука и исходного текста не сохраняются.</p>
            <p>Отозвать согласие можно в любой момент на вкладке «Транскрипт».</p>
            <div className="controls-row">
              <button className="btn primary" autoFocus onClick={() => c.consentTranscript(true)}>Разрешить</button>
              <button className="btn" onClick={() => c.consentTranscript(false)}>Отказаться</button>
            </div>
          </div>
        </div>
      )}
      <main className="stage" style={{ gridTemplateColumns: `1fr 6px ${panelW}px` }}>
        <div className="videos">
          <div className="tiles">{isDoctor ? [patientTile, doctorTile] : [doctorTile, patientTile]}</div>
          <div className="controls" role="toolbar" aria-label="Управление звонком">
            <button className={"btn ctl " + (s.micOn ? "on" : "")} aria-pressed={s.micOn} disabled={s.micBusy} onClick={() => c.toggleMic()}>
              {s.micOn ? "Микрофон вкл." : "Микрофон выкл."}</button>
            <button className={"btn ctl " + (s.camOn ? "on" : "")} aria-pressed={s.camOn} disabled={s.camBusy} onClick={() => c.toggleCamera()}>
              {s.camOn ? "Камера вкл." : "Камера выкл."}</button>
            <button className={"btn ctl " + (s.soundOn ? "on" : "")} aria-pressed={s.soundOn} onClick={() => c.toggleSound()}>
              {s.soundOn ? "Звук вкл." : "Звук выкл."}</button>
            <button className="btn ctl" aria-expanded={showDevices} onClick={() => setShowDevices(!showDevices)}>Устройства</button>
            {isDoctor && s.paired && <button className={"btn ctl " + (s.face.requested ? "on" : "")} onClick={() => c.requestFace(!s.face.requested)}>
              {s.face.requested ? "Анализ запрошен" : "Запросить анализ лица"}</button>}
            {!isDoctor && <button className={"btn ctl " + (s.face.consent ? "on" : "")} aria-pressed={s.face.consent}
              onClick={() => c.setFaceAnalysis(!s.face.consent)}>{s.face.consent ? "Анализ камеры вкл." : "Анализ камеры выкл."}</button>}
            <button className={"btn ctl " + (s.showOverlay ? "on" : "")} aria-pressed={s.showOverlay} onClick={() => c.set({ showOverlay: !s.showOverlay })}>Рамка</button>
            <button className={"btn ctl " + (s.showContour ? "on" : "")} aria-pressed={s.showContour} onClick={() => c.set({ showContour: !s.showContour })}>Контур</button>
            {s.face.consent && <button className="btn ctl" onClick={() => c.recalibrate()}>Калибровать</button>}
            <button className="btn ctl danger" onClick={() => {
              if (!isDoctor || confirm("Завершить консультацию для обоих участников?")) c.leave();
            }}>{isDoctor ? "Завершить" : "Выйти"}</button>
          </div>
          {(s.camError || s.micError) && (
            <div className="banner error" role="alert">
              {s.camError && <div>{s.camError} <button className="link" onClick={() => c.toggleCamera()}>Повторить</button></div>}
              {s.micError && <div>{s.micError} <button className="link" onClick={() => c.toggleMic()}>Повторить</button></div>}
            </div>
          )}
          {showDevices && <div className="devices-pop"><DevicePicker c={c} s={s} /></div>}
        </div>
        <div className="splitter" role="separator" aria-orientation="vertical" tabIndex={0}
          onKeyDown={(e) => {
            if (e.key === "ArrowLeft") setPanelW((w) => Math.min(640, w + 20));
            if (e.key === "ArrowRight") setPanelW((w) => Math.max(280, w - 20));
          }}
          onPointerDown={(e) => {
            const x0 = e.clientX, w0 = panelW;
            const mv = (ev: PointerEvent) => setPanelW(Math.max(280, Math.min(640, w0 + (x0 - ev.clientX))));
            const up = () => {
              window.removeEventListener("pointermove", mv);
              window.removeEventListener("pointerup", up);
            };
            window.addEventListener("pointermove", mv);
            window.addEventListener("pointerup", up);
          }} />
        <aside className={"side " + (drawer ? "open" : "")}>
          <div className="tabs" role="tablist">
            <button role="tab" aria-selected={tab === "chat"} className={tab === "chat" ? "active" : ""} onClick={() => setTab("chat")}>Чат</button>
            <button role="tab" aria-selected={tab === "transcript"} className={tab === "transcript" ? "active" : ""} onClick={() => setTab("transcript")}>
              Транскрипт{s.transcript.status === "active" ? " ●" : ""}</button>
          </div>
          {tab === "chat" ? <ChatPanel c={c} s={s} /> : <TranscriptPanel c={c} s={s} />}
        </aside>
      </main>
    </div>
  );
}

export function patientUrl(): string {
  const pub = (window as any).__svyazConfig?.public_url;
  return (pub || location.origin) + "/join";
}
