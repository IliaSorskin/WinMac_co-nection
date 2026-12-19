"""Управление обработкой речи на сервере (S1–S8)."""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Callable

from ..metrics import Metrics
from ..util import new_id
from .anonymizer import AnonymizerError, LabelBook
from .packets import PacketError, decode
from .scheduler import FairQueue
from .tracks import Fragment, TrackBuffer

log = logging.getLogger("svyaz.speech")

Publish = Callable[[str, int, str, str, dict], None]


@dataclass
class Run:
    room_id: str
    epoch: int
    run_id: str
    origin_ms: float
    active: bool = True
    streams: dict = field(default_factory=dict)  # role -> stream_id
    seg_counter: int = 0
    dropped: int = 0


class SpeechService:
    def __init__(self, cfg: dict, publish: Publish, asr, anonymizer, metrics: Metrics | None = None):
        self.cfg = cfg
        self.publish = publish
        self.asr = asr
        self.anon = anonymizer
        self.metrics = metrics or Metrics()
        self.runs: dict[str, Run] = {}           # room_id -> Run
        self.tracks: dict[str, TrackBuffer] = {}  # stream_id -> buffer
        self.books: dict[tuple, LabelBook] = {}  # (room_id, epoch) -> метки
        self.anon_queues: dict[str, asyncio.Queue] = {}
        self.anon_tasks: dict[str, asyncio.Task] = {}
        self.queue = FairQueue(max_track_backlog_ms=cfg.get("max_track_backlog_ms", 30000),
                               max_total_bytes=cfg.get("max_total_queue_bytes", 64 << 20),
                               on_drop=self._on_drop)
        self._tasks: list[asyncio.Task] = []
        self.enabled = bool(cfg.get("enabled", True))

    # ---- запуск
    async def start(self) -> None:
        if not self.enabled:
            self.asr.status, self.asr.error = "unavailable", "Распознавание отключено в конфигурации"
            return
        await asyncio.gather(self.asr.start(), self.anon.check())
        for _ in range(max(1, getattr(self.asr, "workers", 1))):
            self._tasks.append(asyncio.create_task(self._asr_worker()))
        self._tasks.append(asyncio.create_task(self._tick()))

    async def close(self) -> None:
        for t in self._tasks + list(self.anon_tasks.values()):
            t.cancel()
        self.asr.close()

    def status(self) -> dict:
        asr_ok = self.asr.status == "ready"
        anon_ok = self.anon.status == "ready"
        reason = ""
        if not asr_ok:
            reason = self.asr.error or "Модель распознавания не готова"
        elif not anon_ok:
            reason = self.anon.error or "Модель очистки не готова"
        return {"asr": self.asr.status, "anonymizer": self.anon.status, "ready": asr_ok and anon_ok,
                "reason": reason, "synthetic": bool(getattr(self.asr, "synthetic", False)
                                                     or getattr(self.anon, "synthetic", False))}

    async def recheck(self) -> None:
        await self.anon.check()

    # ---- запуски транскрибации
    def start_run(self, room_id: str, epoch: int, origin_ms: float) -> str:
        self.stop_run(room_id, "restart")
        run = Run(room_id, epoch, new_id("run", 6), origin_ms)
        self.runs[room_id] = run
        self.books.setdefault((room_id, epoch), LabelBook())
        self.metrics.inc("speech_runs_started")
        return run.run_id

    def stop_run(self, room_id: str, reason: str = "stop") -> None:
        run = self.runs.pop(room_id, None)
        if run is None:
            return
        run.active = False
        for sid in list(run.streams.values()):
            tb = self.tracks.pop(sid, None)
            if tb:
                tb.discard()
        removed = self.queue.cancel(room_id, run_id=run.run_id)
        self.metrics.inc("speech_jobs_cancelled", removed)
        q = self.anon_queues.get(room_id)
        if q is not None:
            while not q.empty():
                q.get_nowait()

    def forget_epoch(self, room_id: str, epoch: int) -> None:
        """Смена пациента или закрытие комнаты: удалить контекст меток."""
        run = self.runs.get(room_id)
        if run and run.epoch == epoch:
            self.stop_run(room_id, "epoch")
        self.books.pop((room_id, epoch), None)

    def drop_room(self, room_id: str) -> None:
        self.stop_run(room_id, "closed")
        for k in [k for k in self.books if k[0] == room_id]:
            self.books.pop(k, None)
        t = self.anon_tasks.pop(room_id, None)
        if t:
            t.cancel()
        self.anon_queues.pop(room_id, None)

    def current_run(self, room_id: str) -> Run | None:
        return self.runs.get(room_id)

    # ---- дорожки
    def open_track(self, room_id: str, epoch: int, run_id: str, role: str, clock_offset_ms: float) -> str:
        run = self.runs.get(room_id)
        if run is None or not run.active or run.run_id != run_id or run.epoch != epoch:
            raise PermissionError("run_inactive")
        old = run.streams.get(role)
        if old:
            tb = self.tracks.pop(old, None)
            if tb:
                tb.discard()  # незавершённый буфер прежней дорожки сбрасывается
        stream_id = new_id("st", 6)
        c = self.cfg
        self.tracks[stream_id] = TrackBuffer(
            room_id=room_id, epoch=epoch, run_id=run_id, role=role, stream_id=stream_id,
            session_origin_ms=run.origin_ms, clock_offset_ms=clock_offset_ms,
            end_silence_ms=c.get("end_silence_ms", 600), max_segment_ms=c.get("max_segment_ms", 15000),
            min_speech_ms=c.get("min_speech_ms", 120), vad_threshold_db=c.get("vad_threshold_db", -42.0))
        run.streams[role] = stream_id
        return stream_id

    def close_track(self, stream_id: str, *, flush: bool) -> None:
        tb = self.tracks.pop(stream_id, None)
        if tb is None:
            return
        run = self.runs.get(tb.room_id)
        if run and run.streams.get(tb.role) == stream_id:
            run.streams.pop(tb.role, None)
        if flush and run and run.active and run.run_id == tb.run_id:
            f = tb._finish() if tb.cur is not None else None
            if f:
                asyncio.get_running_loop().create_task(self._enqueue(f))
        else:
            tb.discard()

    async def feed(self, stream_id: str, data: bytes) -> None:
        tb = self.tracks.get(stream_id)
        if tb is None:
            raise PermissionError("stream_closed")
        run = self.runs.get(tb.room_id)
        if run is None or not run.active or run.run_id != tb.run_id:
            raise PermissionError("run_inactive")
        try:
            pkt = decode(data)
        except PacketError:
            self.metrics.inc("audio_bad_packets")
            raise
        self.metrics.inc("audio_blocks_received", pkt.nblocks)
        for f in tb.feed(pkt):
            await self._enqueue(f)

    async def _enqueue(self, f: Fragment) -> None:
        f.created_mono = time.monotonic()
        self.metrics.inc("speech_fragments")
        await self.queue.put(f)
        self.metrics.gauge("speech_queue_len", len(self.queue))

    def _on_drop(self, f: Fragment, reason: str) -> None:
        self.metrics.inc(f"speech_dropped_{reason}")
        run = self.runs.get(f.room_id)
        if run and run.run_id == f.run_id:
            run.dropped += 1
        self.publish(f.room_id, f.epoch, f.run_id, "transcript.gap", {
            "role": f.role, "start_ms": round(f.start_ms), "end_ms": round(f.end_ms),
            "reason": "overload", "dropped_total": run.dropped if run else None})

    # ---- обработка
    def _alive(self, f: Fragment) -> bool:
        run = self.runs.get(f.room_id)
        return bool(run and run.active and run.run_id == f.run_id and run.epoch == f.epoch)

    async def _asr_worker(self) -> None:
        while True:
            f = await self.queue.get()
            self.metrics.gauge("speech_queue_len", len(self.queue))
            self.metrics.gauge("speech_oldest_age_s", self.queue.oldest_age_s())
            if not self._alive(f):
                continue
            t0 = time.monotonic()
            wait_ms = (t0 - f.created_mono) * 1000
            self.metrics.observe("speech_queue_wait", wait_ms)
            try:
                res = await self.asr.transcribe(f.pcm)
            except asyncio.CancelledError:
                raise
            except Exception:
                self.metrics.inc("speech_asr_errors")
                if self._alive(f):
                    self._publish_hidden(f, "asr_error", wait_ms, None, None)
                continue
            asr_ms = (time.monotonic() - t0) * 1000
            self.metrics.observe("speech_asr", asr_ms)
            if res.audio_s > 0:
                self.metrics.observe("speech_rtf_x1000", 1000 * res.proc_s / res.audio_s)
            if not self._alive(f):
                self.metrics.inc("speech_late_discarded")
                continue
            if res.no_speech or not res.text:
                self.metrics.inc("speech_empty")
                continue
            q = self.anon_queues.get(f.room_id)
            if q is None:
                q = self.anon_queues[f.room_id] = asyncio.Queue()
                self.anon_tasks[f.room_id] = asyncio.create_task(self._anon_worker(f.room_id, q))
            await q.put((f, res.text, wait_ms, asr_ms, time.monotonic()))

    async def _anon_worker(self, room_id: str, q: asyncio.Queue) -> None:
        # Одна комната — одна последовательность: метки выдаются в определённом порядке.
        while True:
            f, text, wait_ms, asr_ms, t_in = await q.get()
            if not self._alive(f):
                continue
            book = self.books.setdefault((f.room_id, f.epoch), LabelBook())
            t0 = time.monotonic()
            self.metrics.observe("speech_anon_wait", (t0 - t_in) * 1000)
            try:
                clean = await self.anon.clean(text, book)
            except asyncio.CancelledError:
                raise
            except AnonymizerError as e:
                self.metrics.inc(f"speech_anon_error_{e.reason}")
                if self._alive(f):
                    self._publish_hidden(f, e.reason, wait_ms, asr_ms, (time.monotonic() - t0) * 1000)
                continue
            except Exception:
                self.metrics.inc("speech_anon_error_other")
                if self._alive(f):
                    self._publish_hidden(f, "anonymizer_error", wait_ms, asr_ms, (time.monotonic() - t0) * 1000)
                continue
            anon_ms = (time.monotonic() - t0) * 1000
            self.metrics.observe("speech_anon", anon_ms)
            if not self._alive(f):
                self.metrics.inc("speech_late_discarded")
                continue
            self._publish_segment(f, clean, wait_ms, asr_ms, anon_ms)

    def _seg_id(self, f: Fragment) -> str:
        run = self.runs[f.room_id]
        run.seg_counter += 1
        return f"seg-{run.seg_counter}"

    def _base(self, f: Fragment, wait_ms, asr_ms, anon_ms) -> dict:
        now_server_ms = time.time() * 1000
        return {"segment_id": self._seg_id(f), "role": f.role, "start_ms": round(f.start_ms),
                "end_ms": round(f.end_ms), "gap_before": f.gap_before, "truncated": f.truncated,
                "timing": {"queue_ms": round(wait_ms or 0), "asr_ms": round(asr_ms or 0),
                           "anon_ms": round(anon_ms or 0),
                           "server_lag_ms": round(now_server_ms - f.capture_end_server_ms)}}

    def _publish_segment(self, f: Fragment, text: str, wait_ms, asr_ms, anon_ms) -> None:
        payload = self._base(f, wait_ms, asr_ms, anon_ms)
        payload["text"] = text
        self.metrics.inc("speech_published")
        self.metrics.observe("speech_end_to_publish", payload["timing"]["server_lag_ms"])
        self.publish(f.room_id, f.epoch, f.run_id, "transcript.segment", payload)

    def _publish_hidden(self, f: Fragment, reason: str, wait_ms, asr_ms, anon_ms) -> None:
        payload = self._base(f, wait_ms, asr_ms, anon_ms)
        payload["text"] = None       # исходный текст не передаётся
        payload["hidden"] = True
        payload["reason"] = reason
        self.metrics.inc("speech_hidden")
        self.publish(f.room_id, f.epoch, f.run_id, "transcript.segment", payload)

    async def _tick(self) -> None:
        while True:
            await asyncio.sleep(0.1)
            now = time.time() * 1000
            for tb in list(self.tracks.values()):
                f = tb.flush_if_idle(now)
                if f:
                    await self._enqueue(f)
            self.metrics.gauge("speech_queue_len", len(self.queue))
            self.metrics.gauge("speech_oldest_age_s", round(self.queue.oldest_age_s(), 3))
            self.metrics.gauge("speech_queue_bytes", self.queue.total_bytes)
