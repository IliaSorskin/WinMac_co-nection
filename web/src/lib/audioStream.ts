// Отправка копии своего микрофона сервису речи (S2). Только при активной транскрибации.
// У врача захватывается только его микрофон: не динамики и не голос пациента.
import { Emitter } from "./emitter";

const MAGIC = [0x53, 0x56, 0x41, 0x31]; // "SVA1"

export class AudioStreamer extends Emitter {
  private ctx: AudioContext | null = null;
  private node: AudioWorkletNode | null = null;
  private src: MediaStreamAudioSourceNode | null = null;
  private ws: WebSocket | null = null;
  private seq = 0;
  private stopped = false;
  private retry = 0;
  sentPackets = 0;
  droppedPackets = 0;

  constructor(private roomId: string, private runId: string, private clockOffset: () => number) {
    super();
  }

  async start(track: MediaStreamTrack) {
    this.stopped = false;
    this.ctx = new AudioContext({ latencyHint: "interactive" });
    await this.ctx.audioWorklet.addModule("/assets/audio-worklet.js");
    this.src = this.ctx.createMediaStreamSource(new MediaStream([track]));
    this.node = new AudioWorkletNode(this.ctx, "svyaz-capture", { numberOfInputs: 1, numberOfOutputs: 0 });
    this.node.port.onmessage = (m) => this.onPcm(m.data);
    this.src.connect(this.node);
    this.openWs();
  }

  /** Смена дорожки микрофона: новый источник и новое подключение (буфер старого сбрасывается сервером). */
  async switchTrack(track: MediaStreamTrack | null) {
    if (!this.ctx || !this.node) return;
    this.src?.disconnect();
    this.src = null;
    if (track) {
      this.src = this.ctx.createMediaStreamSource(new MediaStream([track]));
      this.src.connect(this.node);
      this.ws?.close(1000);
    }
  }

  private openWs() {
    if (this.stopped) return;
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/api/v1/rooms/${encodeURIComponent(this.roomId)}/audio`);
    ws.binaryType = "arraybuffer";
    this.ws = ws;
    ws.onopen = () => {
      this.retry = 0;
      ws.send(JSON.stringify({ type: "bind", run_id: this.runId, clock_offset_ms: this.clockOffset() }));
      this.emit("state", "open");
    };
    ws.onclose = (ev) => {
      if (this.ws !== ws) return;
      this.ws = null;
      this.emit("state", "closed");
      if (ev.code === 4009 || ev.code === 4003 || this.stopped) return; // запуск остановлен
      window.setTimeout(() => this.openWs(), Math.min(3000, 300 * 2 ** this.retry++));
    };
  }

  private onPcm(d: { pcm: ArrayBuffer; firstFrame: number; now: number }) {
    if (!this.ctx) return;
    // время захвата первого отсчёта по часам клиента
    const lagS = (d.now - d.firstFrame) / this.ctx.sampleRate;
    const captureMs = Date.now() - lagS * 1000 - (this.ctx.baseLatency || 0) * 1000;
    const pcm = new Uint8Array(d.pcm);
    const nblocks = pcm.length / 640;
    const buf = new ArrayBuffer(18 + pcm.length);
    const dv = new DataView(buf);
    MAGIC.forEach((b, i) => dv.setUint8(i, b));
    dv.setUint32(4, this.seq, true);
    dv.setFloat64(8, captureMs, true);
    dv.setUint16(16, nblocks, true);
    new Uint8Array(buf, 18).set(pcm);
    this.seq += nblocks;
    if (this.ws && this.ws.readyState === WebSocket.OPEN && this.ws.bufferedAmount < 256 * 1024) {
      this.ws.send(buf);
      this.sentPackets++;
    } else {
      this.droppedPackets++;
    }
  }

  stop() {
    this.stopped = true;
    try {
      this.ws?.close(1000);
    } catch {}
    this.ws = null;
    this.src?.disconnect();
    this.node?.disconnect();
    this.ctx?.close();
    this.ctx = null;
    this.node = null;
  }
}
