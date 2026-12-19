"""Справедливая очередь заданий распознавания (S5).

Задания разных комнат обслуживаются по кругу; у каждой дорожки ограничен объём
ожидающего звука; есть общий предел памяти. При переполнении удаляется целый
самый старый фрагмент, а потеря фиксируется вызовом on_drop."""
from __future__ import annotations

import asyncio
import time
from collections import OrderedDict, deque
from typing import Callable

from .tracks import Fragment


class FairQueue:
    def __init__(self, *, max_track_backlog_ms: int, max_total_bytes: int,
                 on_drop: Callable[[Fragment, str], None] | None = None):
        self.max_track_ms = max_track_backlog_ms
        self.max_total = max_total_bytes
        self.on_drop = on_drop or (lambda f, r: None)
        self.rooms: "OrderedDict[str, deque[Fragment]]" = OrderedDict()
        self.total_bytes = 0
        self.track_ms: dict[tuple, float] = {}
        self._cv = asyncio.Condition()
        self.dropped = 0

    @staticmethod
    def _tkey(f: Fragment) -> tuple:
        return (f.room_id, f.epoch, f.run_id, f.role, f.stream_id)

    def __len__(self) -> int:
        return sum(len(q) for q in self.rooms.values())

    def oldest_age_s(self) -> float:
        now = time.monotonic()
        ages = [now - q[0].created_mono for q in self.rooms.values() if q]
        return max(ages) if ages else 0.0

    def _remove(self, f: Fragment, room_q: deque) -> None:
        room_q.remove(f)
        self.total_bytes -= len(f.pcm)
        k = self._tkey(f)
        self.track_ms[k] = self.track_ms.get(k, 0.0) - f.duration_ms
        if self.track_ms[k] <= 0.01:
            self.track_ms.pop(k, None)

    async def put(self, f: Fragment) -> None:
        f.created_mono = f.created_mono or time.monotonic()
        async with self._cv:
            q = self.rooms.setdefault(f.room_id, deque())
            q.append(f)
            self.total_bytes += len(f.pcm)
            k = self._tkey(f)
            self.track_ms[k] = self.track_ms.get(k, 0.0) + f.duration_ms
            # предел ожидания на дорожке
            while self.track_ms.get(k, 0.0) > self.max_track_ms:
                victim = next((x for x in q if self._tkey(x) == k), None)
                if victim is None or victim is f:
                    break
                self._remove(victim, q)
                self.dropped += 1
                self.on_drop(victim, "track_backlog")
            # общий предел памяти
            while self.total_bytes > self.max_total:
                biggest = max(self.rooms.values(), key=lambda d: sum(len(x.pcm) for x in d))
                if not biggest:
                    break
                victim = biggest[0]
                self._remove(victim, biggest)
                self.dropped += 1
                self.on_drop(victim, "memory")
            self._cv.notify()

    async def get(self) -> Fragment:
        async with self._cv:
            while True:
                for room_id in list(self.rooms.keys()):
                    q = self.rooms[room_id]
                    if not q:
                        del self.rooms[room_id]
                        continue
                    f = q[0]
                    self._remove(f, q)
                    # переставить комнату в конец круга
                    self.rooms.move_to_end(room_id)
                    if not q:
                        del self.rooms[room_id]
                    return f
                await self._cv.wait()

    def cancel(self, room_id: str, run_id: str | None = None, epoch: int | None = None) -> int:
        q = self.rooms.get(room_id)
        if not q:
            return 0
        victims = [f for f in q if (run_id is None or f.run_id == run_id) and (epoch is None or f.epoch == epoch)]
        for f in victims:
            self._remove(f, q)
        if not q:
            self.rooms.pop(room_id, None)
        return len(victims)
