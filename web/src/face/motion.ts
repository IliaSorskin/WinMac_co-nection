// Калибровка и распознавание движений головы (F5). Та же логика реализована в
// server/svyaz/motion.py; тест tests/test_motion_parity.py сверяет обе версии на
// одинаковых входных последовательностях.

export type MotionParams = {
  calibSamples: number; calibSpreadDeg: number; maxPitch: number; maxYaw: number; maxRoll: number;
  smoothing: number; turnDeg: number; turnExitDeg: number;
  nodDeg: number; nodReturnDeg: number; nodMinS: number; nodMaxS: number;
  shakeDeg: number; shakeReturnDeg: number; shakeWindowS: number;
};

export const DEFAULT_PARAMS: MotionParams = {
  calibSamples: 10, calibSpreadDeg: 5, maxPitch: 30, maxYaw: 25, maxRoll: 25,
  smoothing: 0.65, turnDeg: 15, turnExitDeg: 10,
  nodDeg: 12, nodReturnDeg: 4, nodMinS: 0.15, nodMaxS: 2.5,
  shakeDeg: 15, shakeReturnDeg: 6, shakeWindowS: 3,
};

export type Angles = { yaw: number; pitch: number; roll: number };

export type MotionState = {
  calibrated: boolean;
  calibProgress: number;     // 0…1
  angles: Angles | null;     // относительно нулевой позы, сглаженные
  direction: "" | "вправо" | "влево";
  lastMotion: "" | "кивок" | "покачивание" | "поворот вправо" | "поворот влево";
  nods: number;
  shakes: number;
  events: string[];          // события этого шага
};

export function wrap180(a: number): number {
  let x = ((a + 180) % 360 + 360) % 360 - 180;
  if (x === -180) x = 180;
  return x;
}

export class MotionTracker {
  p: MotionParams;
  private calib: Angles[] = [];
  private base: Angles | null = null;
  private sm: Angles | null = null;
  private direction: MotionState["direction"] = "";
  private lastMotion: MotionState["lastMotion"] = "";
  nods = 0;
  shakes = 0;
  private nodStart: number | null = null;
  private shakeSides: { side: number; t: number }[] = [];
  private nodHeld = false;

  constructor(p: Partial<MotionParams> = {}) {
    this.p = { ...DEFAULT_PARAMS, ...p };
  }

  /** Полный сброс: ручная калибровка, смена камеры или пациента. */
  reset() {
    this.calib = [];
    this.base = null;
    this.sm = null;
    this.direction = "";
    this.lastMotion = "";
    this.nods = 0;
    this.shakes = 0;
    this.resetPartial();
  }

  /** Потеря лица: сбросить позу и незавершённые движения, калибровка заново. Счётчики сохраняются. */
  faceLost() {
    this.calib = [];
    this.base = null;
    this.sm = null;
    this.direction = "";
    this.resetPartial();
  }

  private resetPartial() {
    this.nodStart = null;
    this.shakeSides = [];
    this.nodHeld = false;
  }

  private spread(list: Angles[], k: keyof Angles) {
    let lo = Infinity, hi = -Infinity;
    for (const a of list) {
      lo = Math.min(lo, a[k]);
      hi = Math.max(hi, a[k]);
    }
    return hi - lo;
  }

  /** raw — абсолютные углы из матрицы, t — монотонное время кадра, с. */
  update(raw: Angles, t: number): MotionState {
    const p = this.p;
    const events: string[] = [];
    if (!this.base) {
      const okPose = Math.abs(raw.pitch) < p.maxPitch && Math.abs(raw.yaw) < p.maxYaw && Math.abs(raw.roll) < p.maxRoll;
      if (!okPose) {
        this.calib = [];
      } else {
        this.calib.push(raw);
        if (this.calib.length > p.calibSamples) this.calib.shift();
        const stable = (["yaw", "pitch", "roll"] as const).every((k) => this.spread(this.calib, k) < p.calibSpreadDeg);
        if (!stable) {
          // оставить только последнее измерение и продолжить набор
          this.calib = [raw];
        } else if (this.calib.length >= p.calibSamples) {
          const n = this.calib.length;
          this.base = {
            yaw: this.calib.reduce((s, a) => s + a.yaw, 0) / n,
            pitch: this.calib.reduce((s, a) => s + a.pitch, 0) / n,
            roll: this.calib.reduce((s, a) => s + a.roll, 0) / n,
          };
          this.sm = { yaw: 0, pitch: 0, roll: 0 };
          events.push("calibrated");
        }
      }
      return this.state(events);
    }
    const rel: Angles = {
      yaw: wrap180(raw.yaw - this.base.yaw),
      pitch: wrap180(raw.pitch - this.base.pitch),
      roll: wrap180(raw.roll - this.base.roll),
    };
    const a = p.smoothing;
    const prev = this.sm!;
    // экспоненциальное сглаживание: доля прежнего значения = smoothing
    this.sm = {
      yaw: wrap180(prev.yaw + (1 - a) * wrap180(rel.yaw - prev.yaw)),
      pitch: wrap180(prev.pitch + (1 - a) * wrap180(rel.pitch - prev.pitch)),
      roll: wrap180(prev.roll + (1 - a) * wrap180(rel.roll - prev.roll)),
    };
    const { yaw, pitch } = this.sm;

    // поворот: событие только при входе в состояние
    if (this.direction === "" && yaw > p.turnDeg) {
      this.direction = "вправо";
      this.lastMotion = "поворот вправо";
      events.push("turn_right");
    } else if (this.direction === "" && yaw < -p.turnDeg) {
      this.direction = "влево";
      this.lastMotion = "поворот влево";
      events.push("turn_left");
    } else if (this.direction !== "" && Math.abs(yaw) < p.turnExitDeg) {
      this.direction = "";
    }

    // кивок: |pitch| ≥ 12° и возврат ниже 4° за 0,15–2,5 с
    if (this.nodStart === null) {
      if (Math.abs(pitch) >= p.nodDeg) {
        this.nodStart = t;
        this.nodHeld = false;
      }
    } else if (Math.abs(pitch) < p.nodReturnDeg) {
      const d = t - this.nodStart;
      if (!this.nodHeld && d >= p.nodMinS && d <= p.nodMaxS) {
        this.nods++;
        this.lastMotion = "кивок";
        events.push("nod");
      }
      this.nodStart = null;
    } else if (t - this.nodStart > p.nodMaxS) {
      this.nodHeld = true; // удержание наклона — не кивок
    }

    // покачивание: повороты в обе стороны за 3 с с возвратом в центр |yaw| < 6°
    const side = yaw >= p.shakeDeg ? 1 : yaw <= -p.shakeDeg ? -1 : 0;
    this.shakeSides = this.shakeSides.filter((s) => t - s.t <= p.shakeWindowS);
    if (side !== 0) {
      const last = this.shakeSides[this.shakeSides.length - 1];
      if (!last || last.side !== side) this.shakeSides.push({ side, t });
    }
    const armed = this.shakeSides.some((s) => s.side < 0) && this.shakeSides.some((s) => s.side > 0);
    if (side === 0 && armed && Math.abs(yaw) < p.shakeReturnDeg) {
      this.shakes++;
      this.lastMotion = "покачивание";
      events.push("shake");
      this.shakeSides = [];
    }
    return this.state(events);
  }

  state(events: string[] = []): MotionState {
    return {
      calibrated: !!this.base,
      calibProgress: this.base ? 1 : Math.min(1, this.calib.length / this.p.calibSamples),
      angles: this.base && this.sm ? { ...this.sm } : null,
      direction: this.direction,
      lastMotion: this.lastMotion,
      nods: this.nods,
      shakes: this.shakes,
      events,
    };
  }
}

/** Углы Эйлера из матрицы преобразования лица MediaPipe (4×4, по столбцам). */
export function anglesFromMatrix(m: ArrayLike<number>): Angles {
  // R[i][j] = m[j*4 + i]
  const r = (i: number, j: number) => m[j * 4 + i];
  const sy = Math.sqrt(r(0, 0) * r(0, 0) + r(1, 0) * r(1, 0));
  const deg = 180 / Math.PI;
  let pitch: number, yaw: number, roll: number;
  if (sy > 1e-6) {
    pitch = Math.atan2(r(2, 1), r(2, 2));
    yaw = Math.atan2(-r(2, 0), sy);
    roll = Math.atan2(r(1, 0), r(0, 0));
  } else {
    pitch = Math.atan2(-r(1, 2), r(1, 1));
    yaw = Math.atan2(-r(2, 0), sy);
    roll = 0;
  }
  return { yaw: yaw * deg, pitch: pitch * deg, roll: roll * deg };
}
