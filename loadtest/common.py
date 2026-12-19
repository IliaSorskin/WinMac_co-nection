"""Общие части нагрузочного стенда (раздел 6): профиль порогов, запись данных, ресурсы, оценка ступени."""
from __future__ import annotations

import csv
import json
import os
import platform
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Пороги раздела 6.3. Фиксируются в profile.json ДО серии замеров.
DEFAULT_THRESHOLDS = {
    "connect_p95_s": 2.0,            # вход → готовность чата
    "media_first_p95_s": 5.0,        # вход → первое декодированное аудио и видео (B–D)
    "chat_p95_ms": 500.0,
    "unexpected_error_rate": 0.01,
    "rtp_loss_max": 0.02,            # доля, отдельно звук и видео, каждое направление
    "rtt_p95_ms": 200.0,
    "fps_min": 12.0, "fps_ok_share": 0.95,
    "freeze_max_s": 2.0,
    "face_rps_min": 6.0, "face_ok_share": 0.95,
    "face_latency_p95_ms": 500.0,
    "transcript_p95_s": 10.0,
    "transcript_match_min": 0.98,
    "queue_growth_max_s": 1.0,
    "queue_drain_s": 30.0,
}

DEFAULT_PROFILE = {
    "ramp_pairs_per_s": 1.0,
    "stabilize_s": 120,
    "measure_s": 600,
    "confirm_s": 1800,
    "repeats": 3,
    "chat_interval_s": 15,
    "chat_bytes": [100, 300],
    "image_interval_s": 120,
    "image_bytes": 262144,
    "video": {"width": 640, "height": 480, "fps": 15, "max_kbps": 800},
    "speech_cycle_s": 60, "speech_doctor_s": 24, "speech_patient_s": 24, "speech_overlap_s": 6,
    "seed": 20261218,
    "thresholds": DEFAULT_THRESHOLDS,
}


def pct(values, p):
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    k = max(0, min(len(v) - 1, int(round(p / 100 * (len(v) - 1)))))
    return v[k]


def git_sha() -> str:
    try:
        return subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], text=True,
                                       stderr=subprocess.DEVNULL).strip()
    except Exception:
        return "nogit"


def environment(extra: dict | None = None) -> dict:
    env = {
        "git_sha": git_sha(),
        "time_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "platform": platform.platform(), "machine": platform.machine(), "python": sys.version.split()[0],
        "cpu_count": os.cpu_count(),
    }
    try:
        import psutil
        env["memory_gb"] = round(psutil.virtual_memory().total / 2**30, 1)
        bat = psutil.sensors_battery()
        env["power_plugged"] = None if bat is None else bat.power_plugged
        env["cpu_freq_mhz"] = getattr(psutil.cpu_freq(), "max", None)
    except Exception:
        pass
    env.update(extra or {})
    return env


class ReportDir:
    def __init__(self, base: Path | None = None, name: str | None = None):
        base = base or (ROOT / "reports" / "load")
        name = name or f"{time.strftime('%Y-%m-%d')}-{git_sha()}"
        self.path = base / name
        self.path.mkdir(parents=True, exist_ok=True)
        self._samples = None
        self._sw = None
        self._lock = threading.Lock()

    def write_json(self, name: str, obj) -> None:
        (self.path / name).write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")

    def event(self, **kw) -> None:
        kw.setdefault("t", round(time.time(), 3))
        with self._lock, open(self.path / "events.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(kw, ensure_ascii=False) + "\n")

    SAMPLE_FIELDS = ["t", "series", "placement", "repeat", "target_n", "actual_n", "pair", "metric", "value"]

    def sample(self, **kw) -> None:
        with self._lock:
            new = not (self.path / "samples.csv").exists()
            with open(self.path / "samples.csv", "a", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=self.SAMPLE_FIELDS)
                if new:
                    w.writeheader()
                kw.setdefault("t", round(time.time(), 3))
                w.writerow({k: kw.get(k, "") for k in self.SAMPLE_FIELDS})

    SUMMARY_FIELDS = ["series", "placement", "repeat", "target_n", "actual_ok_n", "passed", "violated",
                      "connect_p50_s", "connect_p95_s", "connect_p99_s", "chat_p50_ms", "chat_p95_ms", "chat_p99_ms",
                      "chat_n", "chat_lost", "chat_dup", "sha_bad", "errors", "requests",
                      "rtp_loss_max", "rtt_p95_ms", "fps_ok_share_min", "freeze_max_s",
                      "face_ok_share_min", "face_latency_p95_ms", "transcript_p95_s", "transcript_n", "transcript_timeouts",
                      "transcript_match", "worst_pair", "cpu_mean", "cpu_max", "mem_max_gb", "queue_age_max_s"]

    def summary(self, row: dict) -> None:
        with self._lock:
            new = not (self.path / "summary.csv").exists()
            with open(self.path / "summary.csv", "a", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=self.SUMMARY_FIELDS)
                if new:
                    w.writeheader()
                w.writerow({k: row.get(k, "") for k in self.SUMMARY_FIELDS})


class ResourceSampler(threading.Thread):
    """Раз в секунду: CPU, память, swap, сеть; отдельно процессы веб-сервиса, Whisper, Ollama, браузера."""

    def __init__(self, report: ReportDir, tags: dict, interval: float = 1.0):
        super().__init__(daemon=True)
        self.report, self.tags, self.interval = report, dict(tags), interval
        self.stop_ev = threading.Event()
        self.cpu: list[float] = []
        self.mem: list[float] = []

    @staticmethod
    def classify(p) -> str | None:
        try:
            name = (p.name() or "").lower()
            cmd = " ".join(p.cmdline()).lower()
        except Exception:
            return None
        if "ollama" in name:
            return "ollama"
        if "svyaz" in cmd and "python" in name:
            return "web_or_whisper"
        if "multiprocessing" in cmd and "python" in name:
            return "whisper"
        if any(b in name for b in ("chrome", "msedge", "chromium")):
            return "browser"
        return None

    def run(self):
        try:
            import psutil
        except ImportError:
            return
        net0 = psutil.net_io_counters()
        psutil.cpu_percent(None)
        procs = {}
        while not self.stop_ev.wait(self.interval):
            cpu = psutil.cpu_percent(None)
            vm = psutil.virtual_memory()
            sw = psutil.swap_memory()
            net = psutil.net_io_counters()
            self.cpu.append(cpu)
            self.mem.append(vm.used / 2**30)
            base = dict(self.tags)
            for metric, val in (("cpu_pct", cpu), ("mem_used_gb", round(vm.used / 2**30, 3)),
                                ("swap_used_gb", round(sw.used / 2**30, 3)),
                                ("net_tx_mbps", round((net.bytes_sent - net0.bytes_sent) * 8 / 1e6 / self.interval, 3)),
                                ("net_rx_mbps", round((net.bytes_recv - net0.bytes_recv) * 8 / 1e6 / self.interval, 3))):
                self.report.sample(**base, pair="host", metric=metric, value=val)
            net0 = net
            groups: dict[str, float] = {}
            for p in psutil.process_iter():
                g = self.classify(p)
                if not g:
                    continue
                if p.pid not in procs:
                    procs[p.pid] = p
                    try:
                        p.cpu_percent(None)
                    except Exception:
                        pass
                    continue
                try:
                    groups[g] = groups.get(g, 0.0) + p.cpu_percent(None)
                except Exception:
                    pass
            for g, v in groups.items():
                self.report.sample(**base, pair="host", metric=f"proc_cpu_{g}", value=round(v, 1))

    def stop(self):
        self.stop_ev.set()


@dataclass
class StepResult:
    passed: bool
    violated: list = field(default_factory=list)
    row: dict = field(default_factory=dict)
