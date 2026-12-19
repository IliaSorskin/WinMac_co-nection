// Web Worker анализа лица. Классический воркер: модуль MediaPipe подключается
// динамическим import(), а его загрузчик WASM использует importScripts.
// Кадры не покидают браузер пациента; наружу уходят только координаты и матрица.
import { SELECTED } from "./landmarks";

declare const self: any;
let landmarker: any = null;

async function init(base: string) {
  const url = base + "/vendor/tasks-vision/vision_bundle.mjs";
  const vision = await import(/* webpackIgnore: true */ url);
  const fileset = await vision.FilesetResolver.forVisionTasks(base + "/vendor/tasks-vision/wasm");
  landmarker = await vision.FaceLandmarker.createFromOptions(fileset, {
    baseOptions: { modelAssetPath: base + "/models/face_landmarker.task", delegate: "CPU" },
    runningMode: "VIDEO",
    numFaces: 2,
    outputFacialTransformationMatrixes: true,
    outputFaceBlendshapes: false,
  });
}

let lastTs = 0;

self.onmessage = async (e: MessageEvent) => {
  const m = e.data;
  if (m.type === "init") {
    try {
      await init(m.base);
      self.postMessage({ type: "ready" });
    } catch (err: any) {
      self.postMessage({ type: "error", message: String(err?.message || err) });
    }
    return;
  }
  if (m.type === "frame") {
    const bmp: ImageBitmap = m.bitmap;
    const t0 = performance.now();
    try {
      // время кадра должно строго возрастать
      const ts = Math.max(lastTs + 1, Math.round(m.ts));
      lastTs = ts;
      const res = landmarker.detectForVideo(bmp, ts);
      const faces = (res.faceLandmarks || []).map((lm: any[], i: number) => {
        let x0 = 1, y0 = 1, x1 = 0, y1 = 0;
        for (const p of lm) {
          if (p.x < x0) x0 = p.x;
          if (p.y < y0) y0 = p.y;
          if (p.x > x1) x1 = p.x;
          if (p.y > y1) y1 = p.y;
        }
        const mat = res.facialTransformationMatrixes?.[i]?.data;
        return {
          box: [x0, y0, x1, y1],
          points: SELECTED.map((k) => [lm[k].x, lm[k].y]),
          matrix: mat ? Array.from(mat) : null,
        };
      });
      self.postMessage({ type: "result", id: m.id, ts: m.ts, wallTs: m.wallTs, faces, ms: performance.now() - t0 });
    } catch (err: any) {
      self.postMessage({ type: "result", id: m.id, ts: m.ts, wallTs: m.wallTs, faces: null, error: String(err?.message || err),
        ms: performance.now() - t0 });
    } finally {
      bmp.close();
    }
  }
};
