"""F5/F7: правила движений и совпадение Python ↔ TypeScript на одинаковых входах."""
import json
import os
import unittest

import helpers  # noqa: F401  (пути импорта)
from motion_cases import CASES, run_python
from svyaz.motion import MotionTracker, angles_from_matrix, wrap180

HERE = os.path.dirname(__file__)


class MotionRules(unittest.TestCase):
    def final(self, name):
        return run_python(CASES[name])[-1]

    def test_still_60s_at_most_one_false_event(self):
        out = run_python(CASES["calibrate_then_still_60s"])
        self.assertTrue(out[-1]["cal"])
        events = [e for s in out for e in s["ev"] if e != "calibrated"]
        self.assertLessEqual(len(events), 1, events)

    def test_ten_nods_detect_at_least_nine(self):
        self.assertGreaterEqual(self.final("ten_nods")["nods"], 9)
        self.assertLessEqual(self.final("ten_nods")["nods"], 10)

    def test_ten_shakes_detect_at_least_nine(self):
        f = self.final("ten_shakes")
        self.assertGreaterEqual(f["shakes"], 9)
        self.assertLessEqual(f["shakes"], 10)

    def test_turn_hold_single_event(self):
        for name, ev in (("turn_right_hold", "turn_right"), ("turn_left_hold", "turn_left")):
            out = run_python(CASES[name])
            self.assertEqual(sum(1 for s in out for e in s["ev"] if e == ev), 1, name)
            self.assertIn(out[25]["dir"] if out[25]["cal"] else "", ("", "вправо", "влево"))

    def test_slow_tilt_held_is_not_nod(self):
        self.assertEqual(self.final("slow_tilt_not_nod")["nods"], 0)

    def test_half_shake_not_counted(self):
        self.assertEqual(self.final("half_shake_not_counted")["shakes"], 0)

    def test_wrap_around_180(self):
        # Нулевая поза около 179°: отклонение через ±180° должно давать малые относительные углы.
        m = MotionTracker(maxYaw=200)
        rel = []
        for s in CASES["wrap_around"]:
            st = m.update({"yaw": s["yaw"], "pitch": s["pitch"], "roll": s["roll"]}, s["t"])
            if st["angles"]:
                rel.append(st["angles"]["yaw"])
        self.assertTrue(rel)
        self.assertTrue(all(abs(y) <= 25 for y in rel), max(rel, key=abs))
        self.assertEqual(wrap180(190), -170)
        self.assertEqual(wrap180(-190), 170)

    def test_bad_initial_pose_delays_calibration(self):
        out = run_python(CASES["bad_initial_pose"])
        self.assertFalse(out[19]["cal"])
        self.assertTrue(out[-1]["cal"])

    def test_reset_and_face_lost(self):
        m = MotionTracker()
        for i in range(12):
            m.update({"yaw": 0, "pitch": 0, "roll": 0}, i / 10)
        m.nods = 3
        m.face_lost()
        self.assertIsNone(m.base)
        self.assertEqual(m.nods, 3)  # счётчики сохраняются при потере лица
        m.reset()
        self.assertEqual(m.nods, 0)

    def test_matrix_identity(self):
        a = angles_from_matrix([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1])
        self.assertAlmostEqual(a["yaw"], 0)
        self.assertAlmostEqual(a["pitch"], 0)


class Parity(unittest.TestCase):
    def test_python_matches_typescript(self):
        path = os.path.join(HERE, "fixtures", "motion_expected_ts.json")
        with open(path, encoding="utf-8") as f:
            ts = json.load(f)
        for name, case in CASES.items():
            py = run_python(case)
            self.assertEqual(len(py), len(ts[name]), name)
            for i, (a, b) in enumerate(zip(py, ts[name])):
                for k in ("cal", "dir", "nods", "shakes", "ev"):
                    self.assertEqual(a[k], b[k], f"{name}[{i}].{k}")
                if a["a"] is not None:
                    for x, y in zip(a["a"], b["a"]):
                        self.assertAlmostEqual(x, y, places=4, msg=f"{name}[{i}]")


if __name__ == "__main__":
    unittest.main()
