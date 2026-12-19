"""Синтетические эталонные последовательности углов для проверки правил движений (F5, F7)."""
import math

FPS = 10


def _seq(segments):
    """segments: список (длительность_с, функция(t_local) -> (yaw, pitch, roll))."""
    out, t = [], 0.0
    for dur, f in segments:
        n = int(round(dur * FPS))
        for i in range(n):
            y, p, r = f(i / FPS)
            out.append({"t": round(t, 3), "yaw": y, "pitch": p, "roll": r})
            t += 1 / FPS
    return out


def still(dur, y=3.0, p=-5.0, r=1.0, jitter=0.4):
    return (dur, lambda tl: (y + jitter * math.sin(tl * 7), p + jitter * math.cos(tl * 5), r))


def nod(amp=18.0, dur=0.8, base=(3.0, -5.0, 1.0)):
    return (dur, lambda tl: (base[0], base[1] + amp * math.sin(math.pi * tl / dur), base[2]))


def shake(amp=25.0, dur=1.6, base=(3.0, -5.0, 1.0)):
    return (dur, lambda tl: (base[0] + amp * math.sin(2 * math.pi * tl / dur), base[1], base[2]))


def turn_hold(deg=30.0, dur=2.0, base=(3.0, -5.0, 1.0)):
    return (dur, lambda tl: (base[0] + deg * min(1.0, tl / 0.4), base[1], base[2]))


CASES = {
    "calibrate_then_still_60s": _seq([still(60)]),
    "ten_nods": _seq([still(2)] + [s for _ in range(10) for s in (nod(), still(0.8))] + [still(1)]),
    "ten_shakes": _seq([still(2)] + [s for _ in range(10) for s in (shake(), still(0.8))] + [still(1)]),
    "turn_right_hold": _seq([still(2), turn_hold(30, 3), still(1)]),
    "turn_left_hold": _seq([still(2), turn_hold(-30, 3), still(1)]),
    "slow_tilt_not_nod": _seq([still(2), (3.5, lambda tl: (3.0, -5.0 + 16.0 * min(1, tl / 0.5), 1.0)), still(1.5)]),
    "half_shake_not_counted": _seq([still(2), (1.0, lambda tl: (3.0 + 25 * math.sin(math.pi * tl), -5.0, 1.0)), still(2)]),
    "wrap_around": _seq([(3, lambda tl: (179.0 + 0.2 * math.sin(tl * 6), -5.0, 1.0)),
                         (1.0, lambda tl: (179.0 + 20 * math.sin(math.pi * tl), -5.0, 1.0)), (1, lambda tl: (179.0, -5.0, 1.0))]),
    "bad_initial_pose": _seq([still(2, y=40.0), still(2)]),
}


def run_python(case):
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
    from svyaz.motion import MotionTracker
    m = MotionTracker()
    out = []
    for s in case:
        st = m.update({"yaw": s["yaw"], "pitch": s["pitch"], "roll": s["roll"]}, s["t"])
        out.append({"cal": st["calibrated"], "dir": st["direction"], "nods": st["nods"], "shakes": st["shakes"],
                    "ev": st["events"], "a": None if st["angles"] is None else [round(st["angles"][k], 6) for k in ("yaw", "pitch", "roll")]})
    return out
