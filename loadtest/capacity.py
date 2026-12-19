"""Определение предела комнат (раздел 6.4).

Пример (сервис запущен с --load-stand на этом же компьютере):

    python loadtest/capacity.py --series A --base http://localhost:8443
    python loadtest/capacity.py --series D --placement user --media loadtest/media/media.json \\
        --labels loadtest/media/labels.json --base https://192.168.1.20:8443 --cafile certs/ca.crt

Порядок: 1, 2, 4, 8… до первого нарушения → двоичный поиск → N и N+1 по 3 раза →
30-минутное подтверждение. Каждая ступень начинается с чистых комнат."""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
import threading
import time
import urllib.request
import ssl
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "server")]

from common import DEFAULT_PROFILE, ReportDir, ResourceSampler, environment  # noqa: E402


class MetricsPoller(threading.Thread):
    """Опрос /metrics сервиса: очередь речи и активные пары (только агрегаты)."""

    def __init__(self, base, admin, cafile, report, tags):
        super().__init__(daemon=True)
        self.base, self.admin, self.report, self.tags = base, admin, report, tags
        self.ctx = ssl.create_default_context(cafile=cafile) if base.startswith("https") else None
        self.stop_ev = threading.Event()
        self.ages: list[tuple[float, float]] = []
        self.qlen = 0

    def fetch(self):
        req = urllib.request.Request(self.base + "/metrics", headers={"Authorization": f"Bearer {self.admin}"})
        with urllib.request.urlopen(req, timeout=3, context=self.ctx) as r:
            return json.loads(r.read())

    def run(self):
        while not self.stop_ev.wait(1.0):
            try:
                m = self.fetch()
            except Exception:
                continue
            g = m.get("gauges", {})
            age = float(g.get("speech_oldest_age_s", 0) or 0)
            self.qlen = int(g.get("speech_queue_len", 0) or 0)
            self.ages.append((time.monotonic(), age))
            for k, v in (("queue_age_s", age), ("queue_len", self.qlen), ("pairs_active_server", g.get("pairs_active", 0))):
                self.report.sample(**self.tags, pair="server", metric=k, value=v)

    def growth(self, window_s=120) -> float | None:
        if len(self.ages) < 10:
            return None
        t0, t1 = self.ages[0][0], self.ages[-1][0]
        first = [a for t, a in self.ages if t - t0 <= window_s]
        last = [a for t, a in self.ages if t1 - t <= window_s]
        return (sum(last) / len(last)) - (sum(first) / len(first))

    def stop(self):
        self.stop_ev.set()


async def one_step(args, profile, report, series, n, repeat, measure_s=None):
    tags = {"series": series, "placement": args.placement, "repeat": repeat, "target_n": n}
    sampler = ResourceSampler(report, tags) if args.resources else None
    poller = MetricsPoller(args.base, args.admin, args.cafile, report, tags)
    if sampler:
        sampler.start()
    poller.start()
    report.event(kind="step_start", **tags)
    try:
        if series == "A":
            import series_a
            res = await series_a.run_step(args.base, args.admin, n, profile, report, repeat=repeat, placement=args.placement,
                                          cafile=args.cafile, stabilize_s=args.stabilize, measure_s=measure_s or args.measure)
        else:
            import series_browser
            media = json.loads(Path(args.media).read_text(encoding="utf-8")) if args.media else {}
            labels = json.loads(Path(args.labels).read_text(encoding="utf-8")) if args.labels else None
            res = await series_browser.run_step(series, args.base, args.admin, n, profile, report, repeat=repeat,
                                                placement=args.placement, media=media, cafile=args.cafile,
                                                stabilize_s=args.stabilize, measure_s=measure_s or args.measure,
                                                labels=labels, impair_cmd=args.impair_cmd, restore_cmd=args.restore_cmd,
                                                chromium=args.chromium)
        if series in ("D", "E"):
            gr = poller.growth()
            if gr is not None and gr > profile["thresholds"]["queue_growth_max_s"]:
                res.passed = False
                res.violated.append("рост очереди речи")
            # после прекращения подачи звука очередь должна опустеть за 30 с без удаления заданий
            t_end = time.monotonic() + profile["thresholds"]["queue_drain_s"]
            while time.monotonic() < t_end and poller.qlen > 0:
                await asyncio.sleep(1)
            if poller.qlen > 0:
                res.passed = False
                res.violated.append("очередь не опустела за 30 с")
    finally:
        poller.stop()
        if sampler:
            sampler.stop()
    report.event(kind="step_end", passed=res.passed, violated=res.violated, **tags)
    print(f"  {series} N={n} повтор {repeat}: {'пройдена' if res.passed else 'ПРОВАЛ — ' + '; '.join(res.violated)}", flush=True)
    await asyncio.sleep(args.cooldown)  # освобождение ресурсов между ступенями
    return res.passed, res


async def search(args, profile, report, series):
    """Поиск предела по правилу раздела 6.4. Возвращает словарь итога для verdict.json."""
    if series == "E":
        n = max(1, math.floor(0.7 * args.e_capacity))
        ok, res = await one_step(args, profile, report, "E", n, 1)
        return {"n_full": n if ok else None, "first_fail": None if ok else n, "reason": "; ".join(res.violated) or None,
                "note": "устойчивость при 70% найденной ёмкости"}
    passed_max, failed_min = 0, None
    n = 1
    while n <= args.max_n:
        ok, res = await one_step(args, profile, report, series, n, 1)
        if not ok:
            failed_min = n
            reason = "; ".join(res.violated)
            break
        passed_max = n
        n *= 2
    else:
        reason = None
    if passed_max == 0:
        return {"n_full": None, "first_fail": 1, "reason": reason,
                "note": "требования не выполняются уже на одной паре"}
    if failed_min is None:
        return {"n_full": passed_max, "lower_bound": True, "first_fail": None,
                "reason": f"достигнут предел проверки --max-n={args.max_n}", "note": "подтверждено не менее N, максимум не установлен"}
    lo, hi = passed_max, failed_min
    while hi - lo > 1:
        mid = (lo + hi) // 2
        ok, res = await one_step(args, profile, report, series, mid, 1)
        if ok:
            lo = mid
        else:
            hi, reason = mid, "; ".join(res.violated)
    # N и N+1 минимум по три раза
    while lo >= 1:
        oks = [(await one_step(args, profile, report, series, lo, r))[0] for r in range(2, profile["repeats"] + 1)]
        fails = [not (await one_step(args, profile, report, series, lo + 1, r))[0] for r in range(2, profile["repeats"] + 1)]
        if all(oks) and any(fails):
            break
        lo -= 1
    if lo < 1:
        return {"n_full": None, "first_fail": 1, "reason": reason, "note": "нестабильные результаты на 1 паре"}
    confirm = "не выполнялось"
    if not args.no_confirm:
        ok, res = await one_step(args, profile, report, series, lo, 99, measure_s=args.confirm)
        while not ok and lo > 1:
            lo -= 1
            ok, res = await one_step(args, profile, report, series, lo, 99, measure_s=args.confirm)
        confirm = "пройдено" if ok else "не пройдено"
    out = {"n_full": lo, "first_fail": lo + 1, "reason": reason, "confirm": confirm}
    ops = math.floor(0.8 * lo)
    out["ops"] = f"floor(0.8 × {lo}) = {ops}" if ops >= 1 else "при N = 1 целого места для резерва нет"
    return out


def main():
    ap = argparse.ArgumentParser(description="Поиск предела комнат")
    ap.add_argument("--series", required=True, choices=list("ABCDE"))
    ap.add_argument("--base", required=True)
    ap.add_argument("--admin", help="токен администратора стенда (по умолчанию из run/admin_token)")
    ap.add_argument("--cafile")
    ap.add_argument("--placement", default="server", choices=["server", "user"])
    ap.add_argument("--media", help="JSON с путями тестовых медиафайлов (make_media.py)")
    ap.add_argument("--labels", help="JSON размеченных фраз для сопоставления реплик")
    ap.add_argument("--max-n", type=int, default=256)
    ap.add_argument("--stabilize", type=float, default=None)
    ap.add_argument("--measure", type=float, default=None)
    ap.add_argument("--confirm", type=float, default=None)
    ap.add_argument("--cooldown", type=float, default=5.0)
    ap.add_argument("--no-confirm", action="store_true")
    ap.add_argument("--e-capacity", type=int, default=0, help="для серии E: найденная ёмкость D")
    ap.add_argument("--impair-cmd", help="команда включения потерь/задержки (tc netem, clumsy …) для серии E")
    ap.add_argument("--restore-cmd")
    ap.add_argument("--chromium", help="путь к Chrome/Chromium для Playwright")
    ap.add_argument("--resources", action="store_true", help="записывать ресурсы этого компьютера")
    ap.add_argument("--out", help="каталог отчёта (по умолчанию reports/load/<дата>-<commit>)")
    ap.add_argument("--note", help="примечание к стенду для отчёта")
    args = ap.parse_args()
    if not args.admin:
        args.admin = (HERE.parent / "run" / "admin_token").read_text().strip()
    profile = json.loads(json.dumps(DEFAULT_PROFILE))
    if args.stabilize is None:
        args.stabilize = profile["stabilize_s"]
    if args.measure is None:
        args.measure = profile["measure_s"]
    if args.confirm is None:
        args.confirm = profile["confirm_s"]
    profile.update({"stabilize_s": args.stabilize, "measure_s": args.measure, "confirm_s": args.confirm})
    report = ReportDir(Path(args.out).parent if args.out else None, Path(args.out).name if args.out else None)
    env_extra = {"base": args.base, "series": args.series, "placement": args.placement}
    if args.note:
        env_extra["note"] = args.note
    env_path = report.path / "environment.json"
    env = json.loads(env_path.read_text(encoding="utf-8")) if env_path.exists() else environment(env_extra)
    report.write_json("environment.json", env)
    report.write_json("profile.json", profile)  # пороги фиксируются до замеров
    print(f"Отчёт: {report.path}")
    v = asyncio.run(search(args, profile, report, args.series))
    vpath = report.path / "verdict.json"
    verdict = json.loads(vpath.read_text(encoding="utf-8")) if vpath.exists() else {}
    verdict.setdefault(args.placement, {})[args.series] = v
    report.write_json("verdict.json", verdict)
    print("Итог:", json.dumps(v, ensure_ascii=False))
    import plot_report
    plot_report.main(str(report.path))


if __name__ == "__main__":
    main()
