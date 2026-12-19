"""Буфер и детектор речи одной дорожки (S3, S4).

Каждое WSS-подключение аудио — отдельная дорожка со своим буфером и детектором.
Звук разных подключений не объединяется."""
from __future__ import annotations

import math
from array import array
from collections import deque
from dataclasses import dataclass, field

from .packets import BLOCK_BYTES, BLOCK_MS, AudioPacket

SILENCE_BLOCK = bytes(BLOCK_BYTES)
MAX_FILL_BLOCKS = 10        # разрыв до 200 мс заполняется тишиной
PREROLL_BLOCKS = 10         # 200 мс до начала речи
START_VOICED_BLOCKS = 2     # 40 мс речи подряд — начало фрагмента


try:
    import numpy as _np
except ImportError:  # pragma: no cover
    _np = None


def block_db(block: bytes) -> float:
    if _np is not None:
        x = _np.frombuffer(block, dtype="<i2").astype(_np.float32)
        rms = float(_np.sqrt(_np.mean(x * x))) if x.size else 0.0
        return -120.0 if rms < 1 else 20.0 * math.log10(rms / 32768.0)
    a = array("h")
    a.frombytes(block)
    if not a:
        return -120.0
    acc = 0
    for x in a:
        acc += x * x
    rms = math.sqrt(acc / len(a))
    return -120.0 if rms < 1 else 20.0 * math.log10(rms / 32768.0)


@dataclass
class Fragment:
    room_id: str
    epoch: int
    run_id: str
    role: str
    stream_id: str
    index: int
    start_ms: float          # шкала сеанса
    end_ms: float
    pcm: bytes
    voiced_ms: int
    gap_before: bool = False  # перед фрагментом был пропуск звука
    truncated: bool = False   # фрагмент завершён из-за пропуска
    created_mono: float = 0.0
    capture_end_server_ms: float = 0.0

    @property
    def duration_ms(self) -> float:
        return len(self.pcm) / 2 / 16.0


@dataclass
class TrackStats:
    blocks: int = 0
    duplicates: int = 0
    filled: int = 0
    missing: int = 0
    gaps: int = 0
    fragments: int = 0
    discarded_silence: int = 0


class TrackBuffer:
    def __init__(self, *, room_id: str, epoch: int, run_id: str, role: str, stream_id: str,
                 session_origin_ms: float, clock_offset_ms: float, end_silence_ms: int = 600,
                 max_segment_ms: int = 15000, min_speech_ms: int = 120, vad_threshold_db: float = -42.0):
        self.room_id, self.epoch, self.run_id, self.role, self.stream_id = room_id, epoch, run_id, role, stream_id
        self.origin = session_origin_ms
        self.offset = clock_offset_ms
        self.end_blocks = max(1, end_silence_ms // BLOCK_MS)
        self.max_blocks = max(1, max_segment_ms // BLOCK_MS)
        self.min_voiced_blocks = max(1, min_speech_ms // BLOCK_MS)
        self.vad_floor_db = vad_threshold_db
        self.noise_db = -60.0
        self.next_seq: int | None = None
        self.next_capture_ms: float | None = None
        self.preroll: deque = deque(maxlen=PREROLL_BLOCKS)
        self.cur: list[bytes] | None = None
        self.cur_start_ms = 0.0
        self.cur_voiced = 0
        self.silence_run = 0
        self.voiced_run = 0
        self.pending_gap = False
        self.index = 0
        self.stats = TrackStats()
        self.last_block_server_ms = 0.0

    # -- время
    def _session_ms(self, client_capture_ms: float) -> float:
        return client_capture_ms + self.offset - self.origin

    def _threshold(self) -> float:
        return max(self.vad_floor_db, self.noise_db + 12.0)

    # -- приём
    def feed(self, pkt: AudioPacket) -> list[Fragment]:
        out: list[Fragment] = []
        for seq, cap_ms, block in pkt.blocks():
            if self.next_seq is not None and seq < self.next_seq:
                self.stats.duplicates += 1
                continue
            if self.next_seq is not None and seq > self.next_seq:
                missing = seq - self.next_seq
                self.stats.missing += missing
                if missing <= MAX_FILL_BLOCKS:
                    for k in range(missing):
                        self.stats.filled += 1
                        out += self._block(SILENCE_BLOCK, self.next_capture_ms + k * BLOCK_MS, voiced=False)
                else:
                    self.stats.gaps += 1
                    if self.cur is not None:
                        f = self._finish(truncated=True)
                        if f:
                            out.append(f)
                    self.pending_gap = True
                    self.preroll.clear()
            out += self._block(block, cap_ms, voiced=None)
            self.next_seq = seq + 1
            self.next_capture_ms = cap_ms + BLOCK_MS
            self.stats.blocks += 1
            self.last_block_server_ms = cap_ms + self.offset
        return out

    def _block(self, block: bytes, cap_ms: float, voiced: bool | None) -> list[Fragment]:
        db = block_db(block) if voiced is None else -120.0
        is_voiced = db >= self._threshold() if voiced is None else voiced
        if not is_voiced and voiced is None:
            # медленное слежение за уровнем шума только на паузах
            self.noise_db = 0.95 * self.noise_db + 0.05 * max(db, -90.0)
        out: list[Fragment] = []
        if self.cur is None:
            self.preroll.append((block, cap_ms))
            self.voiced_run = self.voiced_run + 1 if is_voiced else 0
            if self.voiced_run >= START_VOICED_BLOCKS:
                self.cur = [b for b, _ in self.preroll]
                self.cur_start_ms = self.preroll[0][1]
                self.cur_voiced = self.voiced_run
                self.silence_run = 0
                self.preroll.clear()
            return out
        self.cur.append(block)
        if is_voiced:
            self.cur_voiced += 1
            self.silence_run = 0
        else:
            self.silence_run += 1
        if self.silence_run >= self.end_blocks:
            f = self._finish()
            if f:
                out.append(f)
        elif len(self.cur) >= self.max_blocks:
            f = self._finish()
            if f:
                out.append(f)
        return out

    def _finish(self, truncated: bool = False) -> Fragment | None:
        blocks = self.cur or []
        voiced = self.cur_voiced
        start = self.cur_start_ms
        # оставить 200 мс хвостовой тишины
        trim = max(0, self.silence_run - PREROLL_BLOCKS)
        if trim:
            blocks = blocks[: len(blocks) - trim]
        self.cur = None
        self.cur_voiced = 0
        self.silence_run = 0
        self.voiced_run = 0
        if voiced < self.min_voiced_blocks or not blocks:
            self.stats.discarded_silence += 1
            return None
        gap_before = self.pending_gap
        self.pending_gap = False
        self.index += 1
        self.stats.fragments += 1
        dur = len(blocks) * BLOCK_MS
        return Fragment(room_id=self.room_id, epoch=self.epoch, run_id=self.run_id, role=self.role,
                        stream_id=self.stream_id, index=self.index,
                        start_ms=self._session_ms(start), end_ms=self._session_ms(start + dur),
                        pcm=b"".join(blocks), voiced_ms=voiced * BLOCK_MS, gap_before=gap_before,
                        truncated=truncated, capture_end_server_ms=start + dur + self.offset)

    def flush_if_idle(self, server_now_ms: float) -> Fragment | None:
        """Звук перестал поступать (микрофон выключен, обрыв): закрыть фрагмент."""
        if self.cur is None:
            return None
        if server_now_ms - self.last_block_server_ms >= self.end_blocks * BLOCK_MS + 200:
            return self._finish()
        return None

    def discard(self) -> None:
        self.cur = None
        self.preroll.clear()
