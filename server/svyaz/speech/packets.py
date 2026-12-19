"""Двоичный формат аудиопакета (S2).

    magic      4 байта  b"SVA1"
    first_seq  uint32   номер первого 20-мс блока в пакете
    capture_ms float64  время захвата первого отсчёта, мс, часы клиента (Date.now)
    nblocks    uint16   число блоков (обычно 5)
    pcm        nblocks * 640 байт, mono int16 LE, 16 000 Гц
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

MAGIC = b"SVA1"
HEADER = struct.Struct("<4sIdH")
SAMPLE_RATE = 16000
BLOCK_SAMPLES = 320
BLOCK_BYTES = BLOCK_SAMPLES * 2
BLOCK_MS = 20
MAX_BLOCKS = 50


class PacketError(ValueError):
    pass


@dataclass
class AudioPacket:
    first_seq: int
    capture_ms: float
    nblocks: int
    pcm: bytes

    def blocks(self):
        for i in range(self.nblocks):
            yield self.first_seq + i, self.capture_ms + i * BLOCK_MS, self.pcm[i * BLOCK_BYTES:(i + 1) * BLOCK_BYTES]


def encode(first_seq: int, capture_ms: float, pcm: bytes) -> bytes:
    if len(pcm) % BLOCK_BYTES:
        raise PacketError("PCM не кратен 640 байтам")
    return HEADER.pack(MAGIC, first_seq, capture_ms, len(pcm) // BLOCK_BYTES) + pcm


def decode(data: bytes) -> AudioPacket:
    if len(data) < HEADER.size:
        raise PacketError("Короткий пакет")
    magic, first_seq, capture_ms, nblocks = HEADER.unpack_from(data)
    if magic != MAGIC:
        raise PacketError("Неверная сигнатура пакета")
    if not 1 <= nblocks <= MAX_BLOCKS:
        raise PacketError("Недопустимое число блоков")
    pcm = data[HEADER.size:]
    if len(pcm) != nblocks * BLOCK_BYTES:
        raise PacketError("Размер PCM не соответствует заголовку")
    if capture_ms != capture_ms or capture_ms < 0:  # NaN
        raise PacketError("Некорректное время захвата")
    return AudioPacket(first_seq, capture_ms, nblocks, pcm)
