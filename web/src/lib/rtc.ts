// Соединение WebRTC одной пары. Врач инициирует предложение, пациент отвечает.
// ICE-кандидаты привязаны к номеру попытки; повторное согласование после сбоя (4.2 п. 2).
import { Emitter } from "./emitter";
import type { EventChannel } from "./events";

export class CallConnection extends Emitter {
  pc: RTCPeerConnection | null = null;
  attempt = "";
  remoteStream = new MediaStream();
  audioTx: RTCRtpTransceiver | null = null;
  videoTx: RTCRtpTransceiver | null = null;
  private localAudio: MediaStreamTrack | null = null;
  private localVideo: MediaStreamTrack | null = null;
  private pendingIce: RTCIceCandidateInit[] = [];
  private restartTimer = 0;
  private offs: (() => void)[] = [];

  constructor(private ch: EventChannel, public role: "doctor" | "patient") {
    super();
    this.offs.push(
      ch.on("rtc.offer", (ev) => this.onOffer(ev.payload)),
      ch.on("rtc.answer", (ev) => this.onAnswer(ev.payload)),
      ch.on("rtc.ice", (ev) => this.onIce(ev.payload)),
      ch.on("rtc.restart", () => role === "doctor" && this.start()),
    );
  }

  private create(): RTCPeerConnection {
    this.pc?.close();
    // Внешние STUN/TURN в базовом профиле выключены: только адреса локальной сети.
    const pc = new RTCPeerConnection({ iceServers: [], bundlePolicy: "max-bundle" });
    this.pc = pc;
    this.remoteStream = new MediaStream();
    pc.ontrack = (e) => {
      this.remoteStream.addTrack(e.track);
      e.track.onunmute = () => this.emit("remote", this.remoteStream);
      this.emit("remote", this.remoteStream);
    };
    pc.onicecandidate = (e) => {
      if (e.candidate) this.ch.send("rtc.ice", { attempt: this.attempt, candidate: e.candidate.toJSON() });
    };
    pc.onconnectionstatechange = () => {
      this.emit("state", pc.connectionState);
      if (pc.connectionState === "failed") this.requestRestart();
      if (pc.connectionState === "disconnected") {
        window.clearTimeout(this.restartTimer);
        this.restartTimer = window.setTimeout(() => {
          if (this.pc === pc && pc.connectionState === "disconnected") this.requestRestart();
        }, 4000);
      }
    };
    return pc;
  }

  private requestRestart() {
    if (this.role === "doctor") this.start();
    else this.ch.send("rtc.restart", { attempt: this.attempt || "0" });
  }

  private async applyLocal() {
    if (this.audioTx) await this.audioTx.sender.replaceTrack(this.localAudio);
    if (this.videoTx) {
      await this.videoTx.sender.replaceTrack(this.localVideo);
      try {
        const p = this.videoTx.sender.getParameters();
        if (!p.encodings || !p.encodings.length) p.encodings = [{}];
        p.encodings[0].maxBitrate = 800_000;
        p.encodings[0].maxFramerate = 15;
        await this.videoTx.sender.setParameters(p);
      } catch {}
    }
  }

  /** Врач: новая попытка соединения. */
  async start() {
    if (this.role !== "doctor") return;
    const pc = this.create();
    const attempt = crypto.randomUUID().slice(0, 8);
    this.attempt = attempt;
    this.pendingIce = [];
    this.audioTx = pc.addTransceiver("audio", { direction: "sendrecv" });
    this.videoTx = pc.addTransceiver("video", { direction: "sendrecv" });
    try {
      await this.applyLocal();
      const offer = await pc.createOffer();
      if (this.pc !== pc) return; // началась более новая попытка
      await pc.setLocalDescription(offer);
      if (this.pc !== pc) return;
      this.ch.send("rtc.offer", { attempt, sdp: pc.localDescription });
      this.emit("state", "connecting");
    } catch (e) {
      if (this.pc === pc) this.emit("state", "failed");
    }
  }

  private async onOffer(p: any) {
    if (this.role !== "patient" || !p?.sdp) return;
    const pc = this.create();
    this.attempt = String(p.attempt);
    this.pendingIce = [];
    try {
      await pc.setRemoteDescription(p.sdp);
      if (this.pc !== pc) return;
      const txs = pc.getTransceivers();
      this.audioTx = txs.find((t) => t.receiver.track.kind === "audio") || null;
      this.videoTx = txs.find((t) => t.receiver.track.kind === "video") || null;
      txs.forEach((t) => (t.direction = "sendrecv"));
      await this.applyLocal();
      const answer = await pc.createAnswer();
      if (this.pc !== pc) return;
      await pc.setLocalDescription(answer);
      this.ch.send("rtc.answer", { attempt: this.attempt, sdp: pc.localDescription });
      this.flushIce();
    } catch {
      if (this.pc === pc) this.emit("state", "failed");
    }
  }

  private async onAnswer(p: any) {
    if (this.role !== "doctor" || !this.pc || String(p.attempt) !== this.attempt) return;
    if (this.pc.signalingState !== "have-local-offer") return;
    try {
      await this.pc.setRemoteDescription(p.sdp);
      this.flushIce();
    } catch {}
  }

  private async onIce(p: any) {
    if (!p?.candidate || String(p.attempt) !== this.attempt) return; // чужая или старая попытка
    if (!this.pc || !this.pc.remoteDescription) {
      this.pendingIce.push(p.candidate);
      return;
    }
    try {
      await this.pc.addIceCandidate(p.candidate);
    } catch {}
  }

  private async flushIce() {
    const list = this.pendingIce;
    this.pendingIce = [];
    for (const c of list) {
      try {
        await this.pc?.addIceCandidate(c);
      } catch {}
    }
  }

  async setAudio(track: MediaStreamTrack | null) {
    this.localAudio = track;
    if (this.audioTx) await this.audioTx.sender.replaceTrack(track);
  }

  async setVideo(track: MediaStreamTrack | null) {
    this.localVideo = track;
    if (this.videoTx) await this.applyLocal();
  }

  /** Метрики WebRTC за интервал для нагрузочных серий и синхронизации графики. */
  async stats(): Promise<any> {
    if (!this.pc) return null;
    const r = await this.pc.getStats();
    const out: any = { inbound: {}, outbound: {}, rtt: null };
    r.forEach((s: any) => {
      if (s.type === "inbound-rtp") {
        out.inbound[s.kind] = {
          packetsReceived: s.packetsReceived, packetsLost: s.packetsLost, framesDecoded: s.framesDecoded,
          framesDropped: s.framesDropped, framesPerSecond: s.framesPerSecond, freezeCount: s.freezeCount,
          totalFreezesDuration: s.totalFreezesDuration, jitterBufferDelay: s.jitterBufferDelay,
          jitterBufferEmittedCount: s.jitterBufferEmittedCount, bytesReceived: s.bytesReceived,
          frameWidth: s.frameWidth, frameHeight: s.frameHeight, codecId: s.codecId,
          totalSamplesReceived: s.totalSamplesReceived, concealedSamples: s.concealedSamples,
        };
      } else if (s.type === "outbound-rtp") {
        out.outbound[s.kind] = { packetsSent: s.packetsSent, bytesSent: s.bytesSent, framesEncoded: s.framesEncoded,
          frameWidth: s.frameWidth, frameHeight: s.frameHeight, framesPerSecond: s.framesPerSecond };
      } else if (s.type === "candidate-pair" && s.nominated && s.state === "succeeded") {
        out.rtt = s.currentRoundTripTime;
      } else if (s.type === "remote-inbound-rtp" && s.roundTripTime != null && out.rtt == null) {
        out.rtt = s.roundTripTime;
      }
    });
    return out;
  }

  close() {
    this.offs.forEach((f) => f());
    window.clearTimeout(this.restartTimer);
    this.pc?.close();
    this.pc = null;
    this.remoteStream.getTracks().forEach((t) => t.stop());
  }
}
