"""Агрегированные метрики без содержимого консультаций (раздел 5.2, 6)."""
from __future__ import annotations

import bisect
import time
from collections import defaultdict, deque


class Window:
    """Скользящее окно наблюдений для перцентилей (последние N значений)."""

    def __init__(self, size: int = 5000):
        self.values: deque = deque(maxlen=size)

    def add(self, v: float) -> None:
        self.values.append(float(v))

    def pct(self, p: float) -> float | None:
        if not self.values:
            return None
        s = sorted(self.values)
        k = max(0, min(len(s) - 1, int(round(p / 100.0 * (len(s) - 1)))))
        return s[k]

    def summary(self) -> dict:
        return {"n": len(self.values), "p50": self.pct(50), "p95": self.pct(95), "p99": self.pct(99)}


class Metrics:
    def __init__(self):
        self.started = time.time()
        self.counters: dict[str, int] = defaultdict(int)
        self.windows: dict[str, Window] = defaultdict(Window)
        self.gauges: dict[str, float] = {}

    def inc(self, name: str, n: int = 1) -> None:
        self.counters[name] += n

    def observe(self, name: str, v: float) -> None:
        self.windows[name].add(v)

    def gauge(self, name: str, v: float) -> None:
        self.gauges[name] = v

    def snapshot(self) -> dict:
        return {
            "uptime_s": round(time.time() - self.started, 1),
            "counters": dict(self.counters),
            "gauges": dict(self.gauges),
            "latency_ms": {k: w.summary() for k, w in self.windows.items()},
        }
