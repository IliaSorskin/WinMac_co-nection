// Индексы опорных точек сетки Face Landmarker (468 точек).
export const FACE_OVAL = [10, 338, 297, 332, 284, 251, 389, 356, 454, 323, 361, 288, 397, 365, 379, 378, 400, 377,
  152, 148, 176, 149, 150, 136, 172, 58, 132, 93, 234, 127, 162, 21, 54, 103, 67, 109];
// глаза (внешние и внутренние углы), кончик носа, углы рта, губы
export const KEY_POINTS = [33, 133, 362, 263, 1, 61, 291, 13, 14];
export const SELECTED = [...FACE_OVAL, ...KEY_POINTS];
export const OVAL_COUNT = FACE_OVAL.length;
// позиции в массиве SELECTED
export const IDX = { leftEyeOuter: OVAL_COUNT, leftEyeInner: OVAL_COUNT + 1, rightEyeInner: OVAL_COUNT + 2,
  rightEyeOuter: OVAL_COUNT + 3, nose: OVAL_COUNT + 4, mouthL: OVAL_COUNT + 5, mouthR: OVAL_COUNT + 6 };
