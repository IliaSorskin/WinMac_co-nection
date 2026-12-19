"""Эталонная реализация правил движений головы на Python (F5).

Совпадает по логике с web/src/face/motion.ts. Используется для проверки
одинаковых входных последовательностей в обеих реализациях и как источник
эталонных числовых последовательностей (F7)."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

DEFAULT_PARAMS = dict(
    calibSamples=10, calibSpreadDeg=5, maxPitch=30, maxYaw=25, maxRoll=25,
    smoothing=0.65, turnDeg=15, turnExitDeg=10,
    nodDeg=12, nodReturnDeg=4, nodMinS=0.15, nodMaxS=2.5,
    shakeDeg=15, shakeReturnDeg=6, shakeWindowS=3,
)


def wrap180(a: float) -> float:
    x = ((a + 180) % 360 + 360) % 360 - 180
    return 180.0 if x == -180 else x


class MotionTracker:
    def __init__(self, **params):
        self.p = {**DEFAULT_PARAMS, **params}
        self.nods = 0
        self.shakes = 0
        self.reset()

    def reset(self):
        self.calib: list[dict] = []
        self.base = None
        self.sm = None
        self.direction = ""
        self.last_motion = ""
        self.nods = 0
        self.shakes = 0
        self._reset_partial()

    def face_lost(self):
        self.calib = []
        self.base = None
        self.sm = None
        self.direction = ""
        self._reset_partial()

    def _reset_partial(self):
        self.nod_start = None
        self.shake_sides: list[list] = []
        self.nod_held = False

    @staticmethod
    def _spread(lst, k):
        vals = [a[k] for a in lst]
        return max(vals) - min(vals)

    def update(self, raw: dict, t: float) -> dict:
        p = self.p
        events: list[str] = []
        if self.base is None:
            ok = abs(raw["pitch"]) < p["maxPitch"] and abs(raw["yaw"]) < p["maxYaw"] and abs(raw["roll"]) < p["maxRoll"]
            if not ok:
                self.calib = []
            else:
                self.calib.append(dict(raw))
                if len(self.calib) > p["calibSamples"]:
                    self.calib.pop(0)
                stable = all(self._spread(self.calib, k) < p["calibSpreadDeg"] for k in ("yaw", "pitch", "roll"))
                if not stable:
                    self.calib = [dict(raw)]
                elif len(self.calib) >= p["calibSamples"]:
                    n = len(self.calib)
                    self.base = {k: sum(a[k] for a in self.calib) / n for k in ("yaw", "pitch", "roll")}
                    self.sm = {"yaw": 0.0, "pitch": 0.0, "roll": 0.0}
                    events.append("calibrated")
            return self.state(events)

        rel = {k: wrap180(raw[k] - self.base[k]) for k in ("yaw", "pitch", "roll")}
        a = p["smoothing"]
        prev = self.sm
        self.sm = {k: wrap180(prev[k] + (1 - a) * wrap180(rel[k] - prev[k])) for k in ("yaw", "pitch", "roll")}
        yaw, pitch = self.sm["yaw"], self.sm["pitch"]

        if self.direction == "" and yaw > p["turnDeg"]:
            self.direction = "вправо"
            self.last_motion = "поворот вправо"
            events.append("turn_right")
        elif self.direction == "" and yaw < -p["turnDeg"]:
            self.direction = "влево"
            self.last_motion = "поворот влево"
            events.append("turn_left")
        elif self.direction != "" and abs(yaw) < p["turnExitDeg"]:
            self.direction = ""

        if self.nod_start is None:
            if abs(pitch) >= p["nodDeg"]:
                self.nod_start = t
                self.nod_held = False
        elif abs(pitch) < p["nodReturnDeg"]:
            d = t - self.nod_start
            if not self.nod_held and p["nodMinS"] <= d <= p["nodMaxS"]:
                self.nods += 1
                self.last_motion = "кивок"
                events.append("nod")
            self.nod_start = None
        elif t - self.nod_start > p["nodMaxS"]:
            self.nod_held = True

        side = 1 if yaw >= p["shakeDeg"] else -1 if yaw <= -p["shakeDeg"] else 0
        self.shake_sides = [s for s in self.shake_sides if t - s[1] <= p["shakeWindowS"]]
        if side != 0:
            last = self.shake_sides[-1] if self.shake_sides else None
            if last is None or last[0] != side:
                self.shake_sides.append([side, t])
        armed = any(s[0] < 0 for s in self.shake_sides) and any(s[0] > 0 for s in self.shake_sides)
        if side == 0 and armed and abs(yaw) < p["shakeReturnDeg"]:
            self.shakes += 1
            self.last_motion = "покачивание"
            events.append("shake")
            self.shake_sides = []
        return self.state(events)

    def state(self, events=None) -> dict:
        return {
            "calibrated": self.base is not None,
            "calibProgress": 1.0 if self.base is not None else min(1.0, len(self.calib) / self.p["calibSamples"]),
            "angles": dict(self.sm) if self.base is not None and self.sm is not None else None,
            "direction": self.direction,
            "lastMotion": self.last_motion,
            "nods": self.nods,
            "shakes": self.shakes,
            "events": list(events or []),
        }


def angles_from_matrix(m) -> dict:
    r = lambda i, j: m[j * 4 + i]  # noqa: E731
    sy = math.sqrt(r(0, 0) ** 2 + r(1, 0) ** 2)
    deg = 180 / math.pi
    if sy > 1e-6:
        pitch = math.atan2(r(2, 1), r(2, 2))
        yaw = math.atan2(-r(2, 0), sy)
        roll = math.atan2(r(1, 0), r(0, 0))
    else:
        pitch = math.atan2(-r(1, 2), r(1, 1))
        yaw = math.atan2(-r(2, 0), sy)
        roll = 0.0
    return {"yaw": yaw * deg, "pitch": pitch * deg, "roll": roll * deg}
