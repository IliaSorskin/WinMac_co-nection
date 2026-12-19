"""Распознавание речи faster-whisper в отдельных процессах (S4).

Процессы не блокируют цикл событий сервиса: приём звука, чат и звонок
продолжают работать, пока модель занята."""
from __future__ import annotations

import asyncio
import logging
import os
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass

log = logging.getLogger("svyaz.asr")

# Известные «галлюцинации» Whisper на тишине и шуме для русского языка.
HALLUCINATIONS = (
    "продолжение следует", "субтитры", "редактор субтитров", "спасибо за просмотр",
    "подписывайтесь на канал", "dimatorzok", "корректор", "до новых встреч",
)


@dataclass
class AsrResult:
    text: str
    no_speech: bool
    proc_s: float
    audio_s: float


_MODEL = None
_PARAMS: dict = {}


def _init_worker(params: dict) -> None:  # выполняется в дочернем процессе
    global _MODEL, _PARAMS
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    from faster_whisper import WhisperModel  # type: ignore
    _PARAMS = params
    _MODEL = WhisperModel(params["model"], device=params["device"], compute_type=params["compute_type"],
                          cpu_threads=params["cpu_threads"], num_workers=1,
                          download_root=params.get("download_root") or None)


def _transcribe(pcm: bytes) -> tuple[str, bool, float, float]:
    import numpy as np  # type: ignore
    t0 = time.perf_counter()
    audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
    segments, _info = _MODEL.transcribe(
        audio, language=_PARAMS["language"], beam_size=_PARAMS["beam_size"], vad_filter=False,
        condition_on_previous_text=False, without_timestamps=True, temperature=0.0,
    )
    parts = []
    no_speech = True
    for seg in segments:
        if seg.no_speech_prob > 0.6 and seg.avg_logprob < -1.0:
            continue
        no_speech = False
        parts.append(seg.text.strip())
    text = " ".join(p for p in parts if p).strip()
    low = text.lower()
    if any(h in low for h in HALLUCINATIONS):
        text, no_speech = "", True
    return text, no_speech, time.perf_counter() - t0, len(audio) / 16000.0


def _warmup() -> bool:
    import numpy as np  # type: ignore
    _MODEL.transcribe(np.zeros(16000, dtype=np.float32), language=_PARAMS["language"], beam_size=1)
    return True


class WhisperPool:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.workers = max(1, int(cfg.get("workers", 1)))
        self.status = "loading"
        self.error = ""
        self._pool: ProcessPoolExecutor | None = None
        self._sem = asyncio.Semaphore(self.workers)

    async def start(self) -> None:
        params = {k: self.cfg[k] for k in ("model", "device", "compute_type", "cpu_threads", "beam_size", "language")}
        params["download_root"] = self.cfg.get("download_root", "")
        try:
            import faster_whisper  # noqa: F401  type: ignore
        except ImportError:
            self.status, self.error = "unavailable", "Пакет faster-whisper не установлен"
            return
        loop = asyncio.get_running_loop()
        try:
            self._pool = ProcessPoolExecutor(max_workers=self.workers, initializer=_init_worker, initargs=(params,))
            await asyncio.gather(*[loop.run_in_executor(self._pool, _warmup) for _ in range(self.workers)])
            self.status = "ready"
        except Exception as e:  # модель не скачана, нет памяти и т. п.
            self.status, self.error = "unavailable", f"Модель распознавания не загрузилась: {type(e).__name__}"
            log.warning("whisper unavailable: %s", type(e).__name__)
            if self._pool:
                self._pool.shutdown(cancel_futures=True)
                self._pool = None

    async def transcribe(self, pcm: bytes) -> AsrResult:
        if self.status != "ready" or self._pool is None:
            raise RuntimeError("asr_unavailable")
        loop = asyncio.get_running_loop()
        async with self._sem:
            text, no_speech, proc, dur = await loop.run_in_executor(self._pool, _transcribe, pcm)
        return AsrResult(text, no_speech, proc, dur)

    def close(self) -> None:
        if self._pool:
            self._pool.shutdown(wait=False, cancel_futures=True)


class ScriptedEngine:
    """Тестовый двигатель: только для автотестов и при allow_fake_engines.
    Возвращает заранее заданные строки по порядку. Явно обозначается в /health."""

    synthetic = True

    def __init__(self, lines: list[str] | None = None, delay_s: float = 0.0):
        self.lines = list(lines or [])
        self.delay = delay_s
        self.status = "ready"
        self.error = ""
        self.workers = 1

    async def start(self) -> None:
        return None

    async def transcribe(self, pcm: bytes) -> AsrResult:
        if self.delay:
            await asyncio.sleep(self.delay)
        text = self.lines.pop(0) if self.lines else "тестовая реплика"
        return AsrResult(text, False, self.delay, len(pcm) / 32000.0)

    def close(self) -> None:
        pass
