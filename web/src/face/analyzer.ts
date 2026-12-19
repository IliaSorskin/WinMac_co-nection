// Анализ лица на стороне пациента: подача кадров 8–12 к/с в Web Worker,
// максимум один ожидающий кадр, снижение частоты при перегрузке (F2).
import { Emitter } from "../lib/emitter";
import { IDX } from "./landmarks";
import { Angles, MotionTracker, anglesFromMatrix } from "./motion";

export type FaceStatus = "off" | "loading" | "unavailable" | "calibrating" | "ok" | "no_face" | "multiple" | "no_pose" | "camera_off" | "error";

export type FaceUpdate = {
  seq: number; ts: number; status: FaceStatus; faces: number;
  box?: number[]; points?: number[][]; angles?: Angles;
  direction?: string; last_motion?: string; nods?: number; shakes?: number;
  calibration?: "progress" | "done"; calib_progress?: number;
};

/** Определение знака угла по смещению опорных точек (нос относительно глаз). */
class AutoSign {
  sum = 0;
  sign = 1;
  decided = false;
  private prev: [number, number] | null = null;
  constructor(private fallback = 1) {
    this.sign = fallback;
  }
  feed(angle: number, cue: number): boolean {
    if (this.prev) {
      const da = angle - this.prev[0];
      const dc = cue - this.prev[1];
      if (Math.abs(da) < 20) this.sum += da * dc;
    }
    this.prev = [angle, cue];
    if (!this.decided && Math.abs(this.sum) > 2.0) {
      const s = this.sum > 0 ? 1 : -1;
      const changed = s !== this.sign;
      this.sign = s;
      this.decided = true;
      return changed;
    }
    return false;
  }
}

export class FaceAnalyzer extends Emitter {
  worker: Worker | null = null;
  status: FaceStatus = "off";
  tracker = new MotionTracker();
  private video: HTMLVideoElement | null = null;
  private busy = false;
  private pending: { bmp: ImageBitmap; ts: number; wallTs: number } | null = null;
  private timer = 0;
  private fps = 10;
  private seq = 0;
  private frameId = 0;
  private yawSign = new AutoSign(1);
  private pitchSign = new AutoSign(1);
  lastUpdate: FaceUpdate | null = null;
  procMs = 0;
  resultsPerSec = 0;
  private resultTimes: number[] = [];

  constructor(private serverNow: () => number) {
    super();
  }

  async start(video: HTMLVideoElement) {
    this.video = video;
    if (this.worker) return;
    this.setStatus("loading");
    this.worker = new Worker("/assets/face-worker.js");
    this.worker.onmessage = (e) => this.onMessage(e.data);
    this.worker.onerror = () => this.setStatus("unavailable");
    this.worker.postMessage({ type: "init", base: location.origin });
  }

  private setStatus(s: FaceStatus) {
    if (this.status !== s) {
      this.status = s;
      this.emit("status", s);
    }
  }

  private onMessage(m: any) {
    if (m.type === "ready") {
      this.setStatus("calibrating");
      this.schedule();
      return;
    }
    if (m.type === "error") {
      this.setStatus("unavailable");
      this.emit("error", m.message);
      return;
    }
    if (m.type === "result") {
      this.busy = false;
      this.procMs = m.ms;
      // перегрузка: снизить частоту, при запасе — вернуть
      const interval = 1000 / this.fps;
      if (m.ms > interval * 0.9 && this.fps > 4) this.fps = Math.max(4, this.fps - 1);
      else if (m.ms < interval * 0.5 && this.fps < 12) this.fps = Math.min(12, this.fps + 0.5);
      const now = performance.now();
      this.resultTimes.push(now);
      this.resultTimes = this.resultTimes.filter((t) => now - t < 1000);
      this.resultsPerSec = this.resultTimes.length;
      this.handleResult(m);
      if (this.pending) {
        const p = this.pending;
        this.pending = null;
        this.send(p);
      }
    }
  }

  private handleResult(m: any) {
    if (this.status === "off" || this.status === "camera_off") return;
    const base: FaceUpdate = { seq: ++this.seq, ts: m.wallTs, status: "ok", faces: 0 };
    let up: FaceUpdate;
    if (!m.faces) {
      up = { ...base, status: "error" };
    } else if (m.faces.length === 0) {
      this.tracker.faceLost();
      up = { ...base, status: "no_face", faces: 0, nods: this.tracker.nods, shakes: this.tracker.shakes };
    } else if (m.faces.length > 1) {
      // несколько лиц: человек автоматически не выбирается, графика скрыта
      up = { ...base, status: "multiple", faces: m.faces.length };
    } else {
      const f = m.faces[0];
      if (!f.matrix) {
        up = { ...base, status: "no_pose", faces: 1, box: f.box };
      } else {
        const a = anglesFromMatrix(f.matrix);
        const p = f.points;
        const eyeMid = [(p[IDX.leftEyeOuter][0] + p[IDX.rightEyeOuter][0]) / 2, (p[IDX.leftEyeOuter][1] + p[IDX.rightEyeOuter][1]) / 2];
        const eyeDist = Math.hypot(p[IDX.leftEyeOuter][0] - p[IDX.rightEyeOuter][0], p[IDX.leftEyeOuter][1] - p[IDX.rightEyeOuter][1]) || 1;
        const yawCue = ((p[IDX.nose][0] - eyeMid[0]) / eyeDist) * 100;
        const pitchCue = ((p[IDX.nose][1] - eyeMid[1]) / eyeDist) * 100;
        const flipped = this.yawSign.feed(a.yaw, yawCue) || this.pitchSign.feed(a.pitch, pitchCue);
        if (flipped) this.tracker.reset();
        const raw = { yaw: a.yaw * this.yawSign.sign, pitch: a.pitch * this.pitchSign.sign, roll: a.roll };
        const st = this.tracker.update(raw, m.ts / 1000);
        up = {
          ...base, status: st.calibrated ? "ok" : "calibrating", faces: 1, box: f.box, points: f.points,
          angles: st.angles || undefined, direction: st.direction, last_motion: st.lastMotion,
          nods: st.nods, shakes: st.shakes, calibration: st.calibrated ? "done" : "progress", calib_progress: st.calibProgress,
        };
      }
    }
    this.setStatus(up.status);
    this.lastUpdate = up;
    this.emit("update", up);
  }

  private schedule() {
    window.clearTimeout(this.timer);
    this.timer = window.setTimeout(() => this.tick(), 1000 / this.fps);
  }

  private async tick() {
    const v = this.video;
    if (!this.worker || this.status === "off" || this.status === "unavailable") return;
    this.schedule();
    if (!v || v.readyState < 2 || !v.videoWidth) return;
    let bmp: ImageBitmap;
    try {
      bmp = await createImageBitmap(v);
    } catch {
      return;
    }
    const item = { bmp, ts: performance.now(), wallTs: this.serverNow() };
    if (this.busy) {
      this.pending?.bmp.close(); // заменить ожидающий кадр самым свежим
      this.pending = item;
    } else {
      this.send(item);
    }
  }

  private send(item: { bmp: ImageBitmap; ts: number; wallTs: number }) {
    this.busy = true;
    this.worker!.postMessage({ type: "frame", id: ++this.frameId, bitmap: item.bmp, ts: item.ts, wallTs: item.wallTs }, [item.bmp]);
  }

  recalibrate() {
    this.tracker.reset();
    this.emit("update", { seq: ++this.seq, ts: this.serverNow(), status: "calibrating", faces: 0, nods: 0, shakes: 0 });
  }

  cameraOff() {
    this.tracker.reset();
    this.pending?.bmp.close();
    this.pending = null;
    if (this.worker) this.setStatus("camera_off");
  }

  cameraOn(video: HTMLVideoElement) {
    this.video = video;
    this.tracker.reset();
    if (this.worker && this.status !== "loading" && this.status !== "unavailable") {
      this.setStatus("calibrating");
      this.schedule();
    }
  }

  stop() {
    window.clearTimeout(this.timer);
    this.pending?.bmp.close();
    this.pending = null;
    this.worker?.terminate();
    this.worker = null;
    this.tracker.reset();
    this.lastUpdate = null;
    this.setStatus("off");
  }
}
