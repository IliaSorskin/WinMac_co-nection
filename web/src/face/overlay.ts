// Отрисовка рамки и контура поверх видео с учётом полей, масштаба и плотности пикселей (F3, F4).
import { OVAL_COUNT } from "./landmarks";

export type OverlayData = { box?: number[]; points?: number[][] } | null;

export function contentRect(video: HTMLVideoElement) {
  const ew = video.clientWidth, eh = video.clientHeight;
  const vw = video.videoWidth || 4, vh = video.videoHeight || 3;
  const scale = Math.min(ew / vw, eh / vh); // object-fit: contain
  const w = vw * scale, h = vh * scale;
  return { x: (ew - w) / 2, y: (eh - h) / 2, w, h };
}

export function drawOverlay(canvas: HTMLCanvasElement, video: HTMLVideoElement, data: OverlayData,
  opts: { mirror: boolean; contour: boolean }) {
  const dpr = window.devicePixelRatio || 1;
  const cw = Math.round(video.clientWidth * dpr), ch = Math.round(video.clientHeight * dpr);
  if (canvas.width !== cw || canvas.height !== ch) {
    canvas.width = cw;
    canvas.height = ch;
  }
  const g = canvas.getContext("2d")!;
  g.setTransform(1, 0, 0, 1, 0, 0);
  g.clearRect(0, 0, cw, ch);
  if (!data || !data.box) return;
  g.scale(dpr, dpr);
  const r = contentRect(video);
  // нормированные координаты исходного незеркального кадра → экран
  const X = (x: number) => r.x + (opts.mirror ? 1 - x : x) * r.w;
  const Y = (y: number) => r.y + y * r.h;
  const [x0, y0, x1, y1] = data.box;
  const left = opts.mirror ? X(x1) : X(x0);
  const right = opts.mirror ? X(x0) : X(x1);
  g.strokeStyle = "#74ca9b";
  g.lineWidth = 2;
  g.strokeRect(left, Y(y0), right - left, Y(y1) - Y(y0));
  if (opts.contour && data.points && data.points.length > OVAL_COUNT) {
    g.strokeStyle = "rgba(116,202,155,0.7)";
    g.lineWidth = 1;
    g.beginPath();
    for (let i = 0; i < OVAL_COUNT; i++) {
      const [x, y] = data.points[i];
      i === 0 ? g.moveTo(X(x), Y(y)) : g.lineTo(X(x), Y(y));
    }
    g.closePath();
    g.stroke();
    g.fillStyle = "#74ca9b";
    for (let i = OVAL_COUNT; i < data.points.length; i++) {
      const [x, y] = data.points[i];
      g.beginPath();
      g.arc(X(x), Y(y), 2, 0, Math.PI * 2);
      g.fill();
    }
  }
}

/** Подпись состояния анализа (F3). Пример: «Лицо в кадре · поворот вправо 18° · наклон вниз 4° · крен 2° · кивков 1». */
export function faceCaption(u: any): string {
  if (!u) return "";
  switch (u.status) {
    case "loading": return "Загрузка модели анализа…";
    case "unavailable": return "Анализ лица недоступен: модель не загружена";
    case "no_face": return "Лицо не найдено";
    case "multiple": return `В кадре несколько лиц (${u.faces}) — анализ приостановлен`;
    case "no_pose": return "Поза недоступна";
    case "camera_off": return "Камера пациента выключена";
    case "off": return "Анализ выключен";
    case "error": return "Ошибка анализа кадра";
    case "calibrating": return `Калибровка: смотрите прямо · ${Math.round((u.calib_progress || 0) * 100)}%`;
  }
  const a = u.angles || { yaw: 0, pitch: 0, roll: 0 };
  const yaw = Math.round(Math.abs(a.yaw)), pitch = Math.round(Math.abs(a.pitch)), roll = Math.round(Math.abs(a.roll));
  const parts = ["Лицо в кадре"];
  parts.push(a.yaw >= 0 ? `поворот вправо ${yaw}°` : `поворот влево ${yaw}°`);
  parts.push(a.pitch >= 0 ? `наклон вниз ${pitch}°` : `наклон вверх ${pitch}°`);
  parts.push(`крен ${roll}°`);
  parts.push(`кивков ${u.nods ?? 0}`);
  parts.push(`покачиваний ${u.shakes ?? 0}`);
  if (u.last_motion) parts.push(`последнее: ${u.last_motion}`);
  return parts.join(" · ");
}
