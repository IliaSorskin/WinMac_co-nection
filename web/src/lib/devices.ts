// Захват камеры и микрофона, тестовые источники (явно обозначенные), перечисление устройств.
export const SYNTH_CAMERA = "synthetic:camera";
export const FILE_MIC = "synthetic:file";

export type DeviceLists = { cameras: MediaDeviceInfo[]; mics: MediaDeviceInfo[]; outputs: MediaDeviceInfo[] };

export async function listDevices(): Promise<DeviceLists> {
  const all = await navigator.mediaDevices.enumerateDevices();
  return {
    cameras: all.filter((d) => d.kind === "videoinput"),
    mics: all.filter((d) => d.kind === "audioinput"),
    outputs: all.filter((d) => d.kind === "audiooutput"),
  };
}

export function outputSelectionSupported(): boolean {
  return typeof (HTMLMediaElement.prototype as any).setSinkId === "function";
}

/** Разрешение на устройства, чтобы показать их названия. Сразу освобождает захват. */
export async function unlockDeviceLabels(): Promise<void> {
  const s = await navigator.mediaDevices.getUserMedia({ audio: true, video: true }).catch(async () =>
    navigator.mediaDevices.getUserMedia({ audio: true }).catch(() => navigator.mediaDevices.getUserMedia({ video: true })),
  );
  s.getTracks().forEach((t) => t.stop());
}

export function describeMediaError(e: any, kind: "camera" | "mic"): string {
  const what = kind === "camera" ? "камере" : "микрофону";
  switch (e?.name) {
    case "NotAllowedError":
    case "SecurityError":
      return `Доступ к ${what} запрещён. Разрешите его в настройках сайта браузера и нажмите «Повторить»`;
    case "NotReadableError":
    case "AbortError":
      return `Устройство занято другим приложением или окном. Закройте его или выберите другое`;
    case "NotFoundError":
    case "OverconstrainedError":
      return `Выбранное устройство не найдено. Выберите другое`;
    default:
      return `Не удалось включить ${kind === "camera" ? "камеру" : "микрофон"}: ${e?.message || e}`;
  }
}

export async function openCamera(deviceId: string): Promise<MediaStreamTrack> {
  if (deviceId === SYNTH_CAMERA) return syntheticCamera();
  const s = await navigator.mediaDevices.getUserMedia({
    video: {
      deviceId: deviceId ? { exact: deviceId } : undefined,
      width: { ideal: 640 },
      height: { ideal: 480 },
      frameRate: { ideal: 15, max: 15 },
    },
  });
  return s.getVideoTracks()[0];
}

export async function openMic(deviceId: string, file?: File | null): Promise<MediaStreamTrack> {
  if (deviceId === FILE_MIC) {
    if (!file) throw new Error("Выберите WAV-файл для тестовой дорожки");
    return fileMic(file);
  }
  const s = await navigator.mediaDevices.getUserMedia({
    audio: {
      deviceId: deviceId ? { exact: deviceId } : undefined,
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
      channelCount: 1,
    },
  });
  return s.getAudioTracks()[0];
}

/** Синтетическая камера: движущееся «лицо» и метка времени. Помечается как тестовая. */
function syntheticCamera(): MediaStreamTrack {
  const c = document.createElement("canvas");
  c.width = 640;
  c.height = 480;
  const g = c.getContext("2d")!;
  const t0 = performance.now();
  let raf = 0;
  const draw = () => {
    const t = (performance.now() - t0) / 1000;
    g.fillStyle = "#24313f";
    g.fillRect(0, 0, 640, 480);
    const x = 320 + Math.sin(t * 0.8) * 120;
    const y = 240 + Math.sin(t * 1.3) * 40;
    g.fillStyle = "#c9a27e";
    g.beginPath();
    g.ellipse(x, y, 80, 105, 0, 0, Math.PI * 2);
    g.fill();
    g.fillStyle = "#1c2430";
    g.beginPath();
    g.arc(x - 28, y - 20, 9, 0, Math.PI * 2);
    g.arc(x + 28, y - 20, 9, 0, Math.PI * 2);
    g.fill();
    g.fillRect(x - 25, y + 40, 50, 8);
    g.fillStyle = "#e24767";
    g.font = "bold 22px sans-serif";
    g.fillText("ТЕСТОВЫЙ ИСТОЧНИК", 20, 36);
    g.fillStyle = "#ffffff";
    g.font = "18px monospace";
    g.fillText(new Date().toISOString().slice(11, 23), 20, 460);
    raf = requestAnimationFrame(draw);
  };
  draw();
  const track = (c as any).captureStream(15).getVideoTracks()[0] as MediaStreamTrack;
  (track as any).__synthetic = true;
  const stop = track.stop.bind(track);
  track.stop = () => {
    cancelAnimationFrame(raf);
    stop();
  };
  return track;
}

/** Тестовая дорожка из файла WAV вместо микрофона (циклически). */
async function fileMic(file: File): Promise<MediaStreamTrack> {
  const ctx = new AudioContext();
  const buf = await ctx.decodeAudioData(await file.arrayBuffer());
  const src = ctx.createBufferSource();
  src.buffer = buf;
  src.loop = true;
  const dst = ctx.createMediaStreamDestination();
  src.connect(dst);
  src.start();
  const track = dst.stream.getAudioTracks()[0];
  (track as any).__synthetic = true;
  const stop = track.stop.bind(track);
  track.stop = () => {
    try {
      src.stop();
    } catch {}
    ctx.close();
    stop();
  };
  return track;
}
