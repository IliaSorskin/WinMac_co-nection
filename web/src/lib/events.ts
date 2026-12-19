// Канал событий WSS: переподключение, курсор, контрольный обмен каждые 5 с,
// оценка смещения часов, запросы с request_id и подтверждением (разделы 4.1 R4, 5.1).
import { Emitter } from "./emitter";
import { newRequestId } from "./api";

export type ServerEvent = { v: number; type: string; room_id: string; epoch: number; event_id?: number; run_id?: string; payload: any };

type Pending = { resolve: (v: any) => void; reject: (e: any) => void; msg: string; timer: number };

export class EventChannel extends Emitter {
  ws: WebSocket | null = null;
  cursor = 0;
  epoch = -1;
  online = false;
  closedForGood = false;
  clockOffset = 0; // server_ms - client_ms
  bestRtt = Infinity;
  lastRtt = 0;
  private lastPong = 0;
  private hbTimer = 0;
  private reconnectTimer = 0;
  private attempts = 0;
  private pending = new Map<string, Pending>();

  constructor(public roomId: string, private heartbeatS = 5) {
    super();
  }

  url() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    return `${proto}//${location.host}/api/v1/rooms/${encodeURIComponent(this.roomId)}/events?cursor=${this.cursor}&epoch=${this.epoch}`;
  }

  connect() {
    if (this.closedForGood) return;
    const ws = new WebSocket(this.url());
    this.ws = ws;
    ws.onopen = () => {
      this.attempts = 0;
      this.lastPong = performance.now();
      this.ping();
      window.clearInterval(this.hbTimer);
      this.hbTimer = window.setInterval(() => this.heartbeat(), this.heartbeatS * 1000);
    };
    ws.onmessage = (m) => this.onMessage(m.data);
    ws.onclose = (ev) => {
      window.clearInterval(this.hbTimer);
      if (this.ws !== ws) return;
      this.ws = null;
      this.setOnline(false);
      // 4001 — сеанс завершён, 4002 — комната закрыта, 4003/4004 — нет доступа
      if ([4001, 4002, 4003, 4004].includes(ev.code)) {
        this.closedForGood = true;
        this.emit("terminated", { code: ev.code });
        this.failPending("Соединение закрыто");
        return;
      }
      if (ev.code === 4010) return; // заменено новым соединением в этой же вкладке
      this.scheduleReconnect();
    };
  }

  private scheduleReconnect() {
    if (this.closedForGood) return;
    const delay = Math.min(5000, 300 * 2 ** this.attempts++) + Math.random() * 200;
    window.clearTimeout(this.reconnectTimer);
    this.reconnectTimer = window.setTimeout(() => this.connect(), delay);
  }

  private setOnline(v: boolean) {
    if (this.online !== v) {
      this.online = v;
      this.emit("online", v);
    }
  }

  private heartbeat() {
    // 15 с без ответа — обрыв (R4)
    if (performance.now() - this.lastPong > 15000) {
      this.setOnline(false);
      this.emit("stalled");
      try {
        this.ws?.close();
      } catch {}
      return;
    }
    this.ping();
  }

  private ping() {
    this.sendRaw({ type: "ping", payload: { client_ts: Date.now() } });
  }

  private onMessage(raw: string) {
    let ev: ServerEvent;
    try {
      ev = JSON.parse(raw);
    } catch {
      return;
    }
    this.lastPong = performance.now();
    if (ev.type === "pong") {
      const now = Date.now();
      const sent = ev.payload.client_ts;
      const rtt = now - sent;
      this.lastRtt = rtt;
      if (rtt <= this.bestRtt * 1.5 || rtt < 50) {
        this.bestRtt = Math.min(this.bestRtt, rtt);
        this.clockOffset = ev.payload.server_ts - (sent + rtt / 2);
      }
      return;
    }
    if (ev.type === "hello") {
      if (ev.epoch !== this.epoch) {
        if (this.epoch !== -1) this.emit("epoch", ev.epoch);
        this.epoch = ev.epoch;
        this.cursor = 0;
      }
      this.setOnline(true);
      this.emit("hello", ev.payload);
      this.resendPending();
      return;
    }
    if (ev.type === "session.reset") {
      // смена пациента: всё прежнего сеанса удаляется
      this.epoch = ev.epoch;
      this.cursor = 0;
      this.failPending("Сеанс сменился");
      this.emit("epoch", ev.epoch);
      this.emit("session.reset", ev.payload);
      return;
    }
    if (ev.epoch !== undefined && this.epoch !== -1 && ev.epoch !== this.epoch) return; // опоздавшее
    if (ev.event_id !== undefined) {
      if (ev.event_id <= this.cursor) return; // дубль
      this.cursor = ev.event_id;
    }
    if (ev.type === "ack" || ev.type === "error") {
      const rid = ev.payload?.request_id;
      const p = rid && this.pending.get(rid);
      if (p) {
        window.clearTimeout(p.timer);
        this.pending.delete(rid);
        ev.type === "ack" ? p.resolve(ev.payload.result) : p.reject(ev.payload);
        return;
      }
    }
    this.emit(ev.type, ev);
  }

  serverNow() {
    return Date.now() + this.clockOffset;
  }

  sendRaw(obj: any): boolean {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(obj));
      return true;
    }
    return false;
  }

  /** Эфемерное событие (сигнализация, трекинг): без подтверждения. */
  send(type: string, payload: any = {}) {
    return this.sendRaw({ type, payload });
  }

  /** Команда с подтверждением и повтором с тем же request_id после переподключения. */
  command(type: string, payload: any = {}, timeoutMs = 15000): Promise<any> {
    const request_id = newRequestId();
    const msg = JSON.stringify({ type, request_id, payload });
    return new Promise((resolve, reject) => {
      const timer = window.setTimeout(() => {
        this.pending.delete(request_id);
        reject({ code: "timeout", message: "Нет подтверждения от сервиса" });
      }, timeoutMs);
      this.pending.set(request_id, { resolve, reject, msg, timer });
      if (this.ws && this.ws.readyState === WebSocket.OPEN) this.ws.send(msg);
    });
  }

  private resendPending() {
    this.pending.forEach((p) => this.ws?.send(p.msg));
  }

  private failPending(message: string) {
    this.pending.forEach((p) => {
      window.clearTimeout(p.timer);
      p.reject({ code: "aborted", message });
    });
    this.pending.clear();
  }

  close() {
    this.closedForGood = true;
    window.clearInterval(this.hbTimer);
    window.clearTimeout(this.reconnectTimer);
    this.failPending("Выход");
    try {
      this.ws?.close(1000);
    } catch {}
    this.ws = null;
  }
}
