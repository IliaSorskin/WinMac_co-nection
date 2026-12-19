// Контроллер консультации: одно состояние для интерфейса, все побочные эффекты здесь.
import { api, ApiError, sha256Hex } from "./api";
import { Emitter } from "./emitter";
import { EventChannel } from "./events";
import { CallConnection } from "./rtc";
import { describeMediaError, openCamera, openMic } from "./devices";
import { AudioStreamer } from "./audioStream";
import { FaceAnalyzer } from "../face/analyzer";
import { FaceSync } from "../face/sync";

export type Role = "doctor" | "patient";
export type ChatMsg = {
  key: string; id?: string; author: Role; ts: number; kind: "text" | "image"; text?: string;
  status: "sending" | "sent" | "error"; error?: string;
  file?: { file_id: string; mime: string; size: number; sha256: string; width: number; height: number; preview: boolean; name: string };
  blobUrl?: string; progress?: number; requestId?: string;
};
export type Segment = { segment_id: string; role: Role; start_ms: number; end_ms: number; text: string | null; hidden?: boolean; reason?: string; gap_before?: boolean };
export type Gap = { role: Role; start_ms: number; end_ms: number; reason: string };

export type CallState = {
  role: Role; roomId: string; code: string | null; epoch: number; expiresAt: number;
  paired: boolean; partnerOnline: boolean; partnerMedia: { camera: boolean; mic: boolean };
  connOnline: boolean; rtcState: string; everConnected: boolean;
  camOn: boolean; micOn: boolean; soundOn: boolean; camBusy: boolean; micBusy: boolean;
  camError: string; micError: string; camDevice: string; micDevice: string; outDevice: string; micFile: File | null;
  localStream: MediaStream | null; remoteStream: MediaStream | null; localSynthetic: boolean;
  chat: ChatMsg[]; segments: Segment[]; gaps: Gap[];
  transcript: { status: string; runId: string | null; reason: string; synthetic: boolean; requested: boolean };
  consentPrompt: boolean; // у пациента: запрос согласия на транскрибацию
  speech: any;
  face: { requested: boolean; consent: boolean; status: string; caption: any; stale: boolean; remoteStatus: string };
  showOverlay: boolean; showContour: boolean;
  warning: string; notice: string; ended: null | { reason: string };
  testSources: boolean; faceAvailable: boolean; limits: any; outputNote: string;
};

const REASONS: Record<string, string> = {
  leave: "Вы вышли из консультации", expired: "Срок комнаты (60 минут) истёк", doctor_timeout: "Врач не вернулся после обрыва связи",
  patient_timeout: "Связь с пациентом не восстановилась", shutdown: "Сервис остановлен", closed: "Врач завершил консультацию",
  session_ended: "Сеанс завершён", replaced: "Консультация открыта в другой вкладке",
};

export class CallController extends Emitter {
  s: CallState;
  ch: EventChannel;
  rtc: CallConnection;
  private camTrack: MediaStreamTrack | null = null;
  private micTrack: MediaStreamTrack | null = null;
  private streamer: AudioStreamer | null = null;
  analyzer: FaceAnalyzer;
  faceSync = new FaceSync();
  localVideoEl: HTMLVideoElement | null = null;
  private statsTimer = 0;
  private tickTimer = 0;
  private keyN = 0;
  private uploads = new Map<string, AbortController>();
  private faceSendLast = 0;
  testStats: any = { rtc: null, faceRps: 0, segments: [] as any[], chatRecv: [] as any[], faceLat: [] as number[], pairStartedMs: 0 };

  constructor(role: Role, roomId: string, cfg: any, init: Partial<CallState> = {}) {
    super();
    this.s = {
      role, roomId, code: null, epoch: 0, expiresAt: Date.now() + 3600_000, paired: false, partnerOnline: false,
      partnerMedia: { camera: false, mic: false }, connOnline: false, rtcState: "new", everConnected: false,
      camOn: false, micOn: false, soundOn: true, camBusy: false, micBusy: false, camError: "", micError: "",
      camDevice: "", micDevice: "", outDevice: "", micFile: null, localStream: null, remoteStream: null, localSynthetic: false,
      chat: [], segments: [], gaps: [],
      transcript: { status: "off", runId: null, reason: "", synthetic: false, requested: false },
      consentPrompt: false, speech: cfg.speech || {},
      face: { requested: false, consent: false, status: "off", caption: null, stale: false, remoteStatus: "" },
      showOverlay: true, showContour: true, warning: "", notice: "", ended: null,
      testSources: !!cfg.test_sources, faceAvailable: !!cfg.face_available, limits: cfg.limits || {}, outputNote: "",
      ...init,
    };
    this.ch = new EventChannel(roomId, cfg.heartbeat_seconds || 5);
    this.rtc = new CallConnection(this.ch, role);
    this.analyzer = new FaceAnalyzer(() => this.ch.serverNow());
    this.wire();
  }

  set(patch: Partial<CallState>) {
    this.s = { ...this.s, ...patch };
    this.emit("change", this.s);
  }

  private wire() {
    const ch = this.ch;
    ch.on("online", (v) => this.set({ connOnline: v }));
    ch.on("hello", (p) => this.applyState(p.state, p.speech));
    ch.on("epoch", () => this.resetSession());
    ch.on("session.reset", (p) => this.applyState(p.state));
    ch.on("terminated", ({ code }) => this.end(code === 4001 ? "session_ended" : code === 4002 ? "closed" : "session_ended"));
    ch.on("room.closed", (ev) => this.end(ev.payload.reason === "leave" ? "closed" : ev.payload.reason));
    ch.on("room.warning", (ev) => this.set({ warning: ev.payload.message }));
    ch.on("participant.state", (ev) => this.onParticipant(ev.payload));
    ch.on("pair.ready", () => this.s.role === "doctor" && this.rtc.start());
    ch.on("media.state", (ev) => this.set({ partnerMedia: { camera: !!ev.payload.camera, mic: !!ev.payload.mic } }));
    ch.on("chat.message", (ev) => this.onChat(ev.payload));
    ch.on("transcript.state", (ev) => this.onTranscriptState(ev.payload));
    ch.on("transcript.segment", (ev) => this.onSegment(ev));
    ch.on("transcript.gap", (ev) => this.set({ gaps: [...this.s.gaps, ev.payload] }));
    ch.on("face.state", (ev) => this.onFaceState(ev.payload));
    ch.on("face.update", (ev) => {
      const now = this.ch.serverNow();
      if (typeof ev.payload.ts === "number") {
        this.testStats.faceLat.push(now - ev.payload.ts);
        if (this.testStats.faceLat.length > 2000) this.testStats.faceLat.shift();
      }
      this.faceSync.push(ev.payload, now);
    });
    ch.on("face.recalibrate", () => this.analyzer.recalibrate());
    ch.on("error", (ev) => this.set({ notice: ev.payload.message }));
    this.rtc.on("remote", (st) => this.set({ remoteStream: st }));
    this.rtc.on("state", (st) => this.set({ rtcState: st, everConnected: this.s.everConnected || st === "connected" }));
    this.analyzer.on("update", (u) => this.onLocalFace(u));
    this.analyzer.on("status", (st) => {
      this.set({ face: { ...this.s.face, status: st } });
      if (st === "unavailable") this.ch.send("face.state", { status: "unavailable", active: false });
    });
  }

  async start() {
    this.ch.connect();
    this.statsTimer = window.setInterval(() => this.pollStats(), 1000);
    this.tickTimer = window.setInterval(() => this.emit("tick"), 1000);
  }

  private applyState(st: any, speech?: any) {
    if (!st) return;
    this.set({
      code: st.code ?? this.s.code, epoch: st.epoch, expiresAt: Date.now() + st.seconds_left * 1000, paired: st.paired,
      partnerOnline: this.s.role === "doctor" ? st.participants.patient.online : st.participants.doctor.online,
      transcript: { ...this.s.transcript, status: st.transcript.status, runId: st.transcript.run_id, requested: st.transcript.requested },
      consentPrompt: this.s.role === "patient" && st.transcript.status === "awaiting_consent",
      face: { ...this.s.face, requested: st.face_requested, consent: st.consent.face },
      speech: speech || this.s.speech,
    });
    this.testStats.pairStartedMs = st.pair_started_ms || 0;
    if (this.s.transcript.status === "active" && this.s.transcript.runId) this.ensureStreamer();
    this.announceMedia();
  }

  /** Смена пациента без выхода врача: исчезают сообщения, черновики, картинки, отложенные ответы и транскрипт. */
  private resetSession() {
    this.stopStreamer();
    this.uploads.forEach((a) => a.abort());
    this.uploads.clear();
    this.s.chat.forEach((m) => m.blobUrl && URL.revokeObjectURL(m.blobUrl));
    this.faceSync.reset();
    if (this.s.role === "patient") this.analyzer.stop();
    this.set({
      chat: [], segments: [], gaps: [], consentPrompt: false, paired: false, partnerOnline: false,
      transcript: { status: "off", runId: null, reason: "", synthetic: false, requested: false },
      face: { requested: false, consent: false, status: "off", caption: null, stale: false, remoteStatus: "" },
      remoteStream: null, rtcState: "new", partnerMedia: { camera: false, mic: false },
    });
    this.emit("draft.clear");
  }

  private onParticipant(p: any) {
    const partner = this.s.role === "doctor" ? "patient" : "doctor";
    if (p.role !== partner) return;
    this.set({ partnerOnline: !!p.online, paired: this.s.role === "doctor" ? !!p.present : true });
    if (!p.online) this.set({ notice: partner === "patient" ? "Связь с пациентом прервана, ждём восстановления" : "Связь с врачом прервана, ждём восстановления" });
    else this.set({ notice: "" });
    if (this.s.role === "doctor" && p.online && p.reconnected) this.rtc.start();
    if (p.online) this.announceMedia();
  }

  private announceMedia() {
    this.ch.send("media.state", { attempt: "0", camera: this.s.camOn, mic: this.s.micOn });
  }

  // ---------------- устройства
  async toggleCamera() {
    if (this.s.camBusy) return;
    if (this.s.camOn) return this.stopCamera();
    this.set({ camBusy: true, camError: "" });
    try {
      const t = await openCamera(this.s.camDevice);
      this.camTrack = t;
      t.onended = () => {
        this.stopCamera();
        this.set({ camError: "Камера отключена или занята. Выберите устройство и нажмите «Повторить»" });
      };
      await this.rtc.setVideo(t);
      this.set({ camOn: true, localStream: this.buildLocal(), localSynthetic: !!(t as any).__synthetic });
      if (this.s.role === "patient" && this.analyzer.worker && this.localVideoEl) this.analyzer.cameraOn(this.localVideoEl);
    } catch (e: any) {
      this.set({ camError: describeMediaError(e, "camera") });
    } finally {
      this.set({ camBusy: false });
      this.announceMedia();
    }
  }

  private async stopCamera() {
    this.camTrack?.stop();
    this.camTrack = null;
    await this.rtc.setVideo(null);
    this.set({ camOn: false, localStream: this.buildLocal(), localSynthetic: false });
    if (this.s.role === "patient") {
      this.analyzer.cameraOff();
      this.ch.send("face.update", { status: "camera_off", seq: Date.now(), ts: this.ch.serverNow() });
    }
    this.announceMedia();
  }

  async toggleMic() {
    if (this.s.micBusy) return;
    if (this.s.micOn) {
      this.micTrack?.stop();
      this.micTrack = null;
      await this.rtc.setAudio(null);
      await this.streamer?.switchTrack(null); // обработка этой дорожки прекращается
      this.set({ micOn: false });
      this.announceMedia();
      return;
    }
    this.set({ micBusy: true, micError: "" });
    try {
      const t = await openMic(this.s.micDevice, this.s.micFile);
      this.micTrack = t;
      t.onended = () => {
        this.micTrack = null;
        this.rtc.setAudio(null);
        this.set({ micOn: false, micError: "Микрофон отключён. Выберите устройство и нажмите «Повторить»" });
        this.announceMedia();
      };
      await this.rtc.setAudio(t);
      this.set({ micOn: true });
      if (this.streamer) await this.streamer.switchTrack(t);
      else this.ensureStreamer();
    } catch (e: any) {
      this.set({ micError: e?.name ? describeMediaError(e, "mic") : String(e?.message || e) });
    } finally {
      this.set({ micBusy: false });
      this.announceMedia();
    }
  }

  toggleSound() {
    this.set({ soundOn: !this.s.soundOn });
  }

  async setDevice(kind: "camDevice" | "micDevice" | "outDevice", id: string) {
    this.set({ [kind]: id } as any);
    if (kind === "camDevice" && this.s.camOn) {
      await this.stopCamera();
      if (this.s.role === "patient") this.analyzer.tracker.reset(); // смена камеры сбрасывает калибровку
      await this.toggleCamera();
    }
    if (kind === "micDevice" && this.s.micOn) {
      await this.toggleMic();
      await this.toggleMic();
    }
  }

  private buildLocal(): MediaStream | null {
    const tracks = [this.camTrack].filter(Boolean) as MediaStreamTrack[];
    return tracks.length ? new MediaStream(tracks) : null;
  }

  // ---------------- чат
  private key() {
    return `k${++this.keyN}`;
  }

  async sendText(text: string): Promise<boolean> {
    const key = this.key();
    const msg: ChatMsg = { key, author: this.s.role, ts: Date.now(), kind: "text", text, status: "sending" };
    this.set({ chat: [...this.s.chat, msg] });
    try {
      const r = await this.ch.command("chat.send", { text });
      this.patchMsg(key, { status: "sent", id: r.message_id });
      return true;
    } catch (e: any) {
      this.set({ chat: this.s.chat.filter((m) => m.key !== key) });
      this.set({ notice: e?.message || "Сообщение не отправлено" });
      return false; // черновик сохраняется у вызывающего
    }
  }

  private patchMsg(key: string, patch: Partial<ChatMsg>) {
    this.set({ chat: this.s.chat.map((m) => (m.key === key ? { ...m, ...patch } : m)) });
  }

  private onChat(p: any) {
    this.testStats.chatRecv.push({ id: p.message_id, author: p.author, ts: p.ts, recv: this.ch.serverNow(), sha: p.sha256 });
    if (this.testStats.chatRecv.length > 500) this.testStats.chatRecv.shift();
    const mine = p.author === this.s.role;
    if (mine) {
      // своё сообщение уже показано; обновить идентификатор
      const exists = this.s.chat.find((m) => m.id === p.message_id || (m.kind === "image" && m.file?.file_id === p.file_id));
      if (exists) {
        this.patchMsg(exists.key, { status: "sent", id: p.message_id, file: p.kind === "image" ? p : exists.file });
        return;
      }
    }
    if (this.s.chat.some((m) => m.id === p.message_id)) return;
    const msg: ChatMsg = { key: this.key(), id: p.message_id, author: p.author, ts: p.ts, kind: p.kind, text: p.text, status: "sent",
      file: p.kind === "image" ? p : undefined };
    this.set({ chat: [...this.s.chat, msg] });
    if (p.kind === "image" && p.preview) this.loadPreview(msg);
  }

  private async loadPreview(msg: ChatMsg) {
    try {
      const blob: Blob = await api("GET", `/api/v1/rooms/${this.s.roomId}/images/${msg.file!.file_id}`);
      const got = await sha256Hex(await blob.arrayBuffer());
      if (got !== msg.file!.sha256) throw new Error("SHA-256 не совпадает");
      this.patchMsg(msg.key, { blobUrl: URL.createObjectURL(blob) });
      this.testStats.chatRecv.push({ id: msg.id, shaOk: true, recv: this.ch.serverNow() });
    } catch (e: any) {
      this.patchMsg(msg.key, { error: "Не удалось получить изображение: " + (e?.message || e) });
    }
  }

  async downloadImage(m: ChatMsg) {
    const blob: Blob = await api("GET", `/api/v1/rooms/${this.s.roomId}/images/${m.file!.file_id}?download=1`);
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = m.file!.name || "image";
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  async sendImage(file: File) {
    const lim = this.s.limits;
    if (file.size < 1) return this.set({ notice: "Пустой файл не отправлен" });
    if (file.size > (lim.max_image_bytes || 5 << 20)) return this.set({ notice: "Изображение больше 5 МиБ" });
    const key = this.key();
    const buf = await file.arrayBuffer();
    const sha = await sha256Hex(buf);
    let mime = file.type;
    if (!mime && /\.(heic|heif)$/i.test(file.name)) mime = "image/heic";
    const msg: ChatMsg = { key, author: this.s.role, ts: Date.now(), kind: "image", status: "sending", progress: 0,
      file: { file_id: "", mime, size: file.size, sha256: sha, width: 0, height: 0, preview: false, name: file.name } };
    if (/^image\/(jpeg|png|gif|webp|bmp)$/.test(mime)) msg.blobUrl = URL.createObjectURL(file);
    this.set({ chat: [...this.s.chat, msg] });
    const abort = new AbortController();
    this.uploads.set(key, abort);
    try {
      const r = await api("POST", `/api/v1/rooms/${this.s.roomId}/images`, { size: file.size, mime, sha256: sha, name: file.name });
      this.patchMsg(key, { file: { ...msg.file!, file_id: r.file_id } });
      const chunk = r.chunk_bytes || 262144;
      let off = 0;
      let retries = 0;
      while (off < file.size) {
        try {
          const res = await api("PUT", `/api/v1/rooms/${this.s.roomId}/images/${r.file_id}`, undefined, {
            body: buf.slice(off, off + chunk), headers: { "Upload-Offset": String(off) }, signal: abort.signal });
          off = res.next_offset;
          retries = 0;
          this.patchMsg(key, { progress: off / file.size });
        } catch (e: any) {
          if (abort.signal.aborted) throw e;
          if (e instanceof ApiError && e.status === 409) {
            // продолжить с подтверждённого смещения
            const st = await api("GET", `/api/v1/rooms/${this.s.roomId}/images/${r.file_id}?status=1`);
            off = st.next_offset;
            continue;
          }
          if (e instanceof ApiError && e.status !== 0) throw e;
          if (++retries > 20) throw e;
          await new Promise((res) => setTimeout(res, Math.min(3000, 300 * retries)));
        }
      }
      this.patchMsg(key, { status: "sent", progress: 1 });
    } catch (e: any) {
      this.patchMsg(key, { status: "error", error: abort.signal.aborted ? "Загрузка отменена" : e?.message || String(e) });
    } finally {
      this.uploads.delete(key);
    }
  }

  async cancelUpload(m: ChatMsg) {
    this.uploads.get(m.key)?.abort();
    if (m.file?.file_id) await api("DELETE", `/api/v1/rooms/${this.s.roomId}/images/${m.file.file_id}`).catch(() => {});
  }

  // ---------------- транскрибация
  async requestTranscript() {
    try {
      await this.ch.command("transcript.start");
    } catch (e: any) {
      this.set({ notice: e.message });
    }
  }
  async stopTranscript() {
    await this.ch.command("transcript.stop").catch((e) => this.set({ notice: e.message }));
  }
  async consentTranscript(grant: boolean) {
    this.set({ consentPrompt: false });
    if (!grant) {
      await this.ch.command("consent.revoke", { feature: "transcript" }).catch(() => {});
      return;
    }
    await this.ch.command("consent.grant", { feature: "transcript" }).catch((e) => this.set({ notice: e.message }));
  }

  private onTranscriptState(p: any) {
    this.set({
      transcript: { status: p.status, runId: p.run_id, reason: p.reason || "", synthetic: !!p.synthetic, requested: p.status !== "off" },
      consentPrompt: this.s.role === "patient" && p.status === "awaiting_consent",
      speech: p.speech || this.s.speech,
    });
    if (p.status === "active") this.ensureStreamer();
    else this.stopStreamer();
    if (p.status === "off" && p.by === "patient" && this.s.role === "doctor") this.set({ notice: "Пациент отозвал согласие на транскрибацию" });
  }

  private ensureStreamer() {
    const t = this.s.transcript;
    if (t.status !== "active" || !t.runId || !this.micTrack) return;
    if (this.streamer) return;
    this.streamer = new AudioStreamer(this.s.roomId, t.runId, () => this.ch.clockOffset);
    this.streamer.start(this.micTrack).catch(() => this.set({ notice: "Не удалось начать захват звука для расшифровки" }));
  }

  private stopStreamer() {
    this.streamer?.stop();
    this.streamer = null;
  }

  private onSegment(ev: any) {
    const p = ev.payload as Segment;
    if (ev.run_id && this.s.transcript.runId && ev.run_id !== this.s.transcript.runId) {
      // строки прежнего запуска в этой консультации допустимы только из журнала
    }
    if (this.s.segments.some((x) => x.segment_id === p.segment_id && x.start_ms === p.start_ms)) return;
    this.testStats.segments.push({ id: p.segment_id, role: p.role, start: p.start_ms, end: p.end_ms, recv: this.ch.serverNow(),
      hidden: !!p.hidden, text: p.text });
    if (this.testStats.segments.length > 1000) this.testStats.segments.shift();
    const segs = [...this.s.segments, p].sort((a, b) => a.start_ms - b.start_ms || a.segment_id.localeCompare(b.segment_id, "en", { numeric: true }));
    this.set({ segments: segs });
  }

  exportTranscript() {
    const fmt = (ms: number) => {
      const s = Math.max(0, Math.round(ms / 1000));
      return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
    };
    const lines = ["Очищенная расшифровка консультации «Связь»", `Выгружено: ${new Date().toLocaleString("ru-RU")}`,
      "Текст получен автоматическим распознаванием и очисткой; возможны ошибки и пропуски.", ""];
    for (const g of this.s.segments) {
      const who = g.role === "doctor" ? "Врач" : "Пациент";
      lines.push(`[${fmt(g.start_ms)}–${fmt(g.end_ms)}] ${who}: ${g.hidden ? "(фрагмент скрыт)" : g.text}`);
    }
    const blob = new Blob(["\ufeff" + lines.join("\r\n") + "\r\n"], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `transcript-${new Date().toISOString().slice(0, 16).replace(/[:T]/g, "-")}.txt`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  // ---------------- анализ лица
  async requestFace(on: boolean) {
    await this.ch.command("face.request", { on }).catch((e) => this.set({ notice: e.message }));
  }

  async setFaceAnalysis(on: boolean) {
    if (on) {
      if (!this.s.faceAvailable) return this.set({ notice: "Модель анализа лица не установлена на сервисе" });
      await this.ch.command("consent.grant", { feature: "face" }).catch(() => {});
      if (this.localVideoEl) await this.analyzer.start(this.localVideoEl);
      if (!this.s.camOn) this.analyzer.cameraOff();
    } else {
      this.analyzer.stop();
      await this.ch.command("consent.revoke", { feature: "face" }).catch(() => {});
    }
  }

  recalibrate() {
    if (this.s.role === "patient") this.analyzer.recalibrate();
    else this.ch.send("face.recalibrate", { attempt: "0" });
  }

  private onFaceState(p: any) {
    if ("consent" in p || "requested" in p)
      this.set({ face: { ...this.s.face, requested: p.requested ?? this.s.face.requested, consent: p.consent ?? this.s.face.consent } });
    if ("status" in p) this.set({ face: { ...this.s.face, remoteStatus: p.status } });
    if (this.s.role === "doctor" && p.consent === false) this.faceSync.reset();
  }

  private onLocalFace(u: any) {
    this.testStats.faceRps = this.analyzer.resultsPerSec;
    this.set({ face: { ...this.s.face, caption: u } });
    if (!this.s.face.consent) return;
    const now = performance.now();
    if (now - this.faceSendLast < 1000 / 12) return; // не чаще 12 Гц
    this.faceSendLast = now;
    const showable = u.status === "ok" || u.status === "calibrating";
    this.ch.send("face.update", showable ? u : { seq: u.seq, ts: u.ts, status: u.status, faces: u.faces, nods: u.nods, shakes: u.shakes });
  }

  private async pollStats() {
    const st = await this.rtc.stats().catch(() => null);
    if (st) {
      this.faceSync.updateDelay(st);
      this.testStats.rtc = { at: Date.now(), ...st };
    }
  }

  // ---------------- выход
  async leave() {
    try {
      await api("POST", `/api/v1/rooms/${this.s.roomId}/leave`, {});
    } catch {}
    this.end(this.s.role === "doctor" ? "closed_by_me" : "leave");
  }

  end(reason: string) {
    if (this.s.ended) return;
    this.ch.close();
    this.rtc.close();
    this.stopStreamer();
    this.analyzer.stop();
    this.camTrack?.stop();
    this.micTrack?.stop();
    this.camTrack = this.micTrack = null;
    this.uploads.forEach((a) => a.abort());
    window.clearInterval(this.statsTimer);
    window.clearInterval(this.tickTimer);
    this.s.chat.forEach((m) => m.blobUrl && URL.revokeObjectURL(m.blobUrl));
    // Врач, закрывший комнату сам, может сохранить полученный очищенный текст из памяти вкладки (R6).
    const keepTranscript = this.s.role === "doctor" && reason === "closed_by_me";
    this.set({
      ended: { reason: reason === "closed_by_me" ? "Вы завершили консультацию" : REASONS[reason] || "Консультация завершена" },
      chat: [], localStream: null, remoteStream: null, camOn: false, micOn: false,
      segments: keepTranscript ? this.s.segments : [], gaps: [],
    });
  }
}
