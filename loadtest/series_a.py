"""Серия A: комнаты и чат без мультимедиа (асинхронный генератор HTTP + WebSocket).

Каждая пара: врач получает сессию через стендовый эндпоинт, создаёт комнату, пациент входит,
оба держат WSS, обмениваются сообщениями 100–300 байт раз в 15 с, периодически изображением
256 КиБ с проверкой SHA-256 у получателя, затем выходят."""
from __future__ import annotations

import asyncio
import hashlib
import json
import random
import struct
import time
import uuid
import zlib

from common import ReportDir, StepResult, pct
from svyaz_client import Client


def png_with_size(target: int, rng: random.Random) -> bytes:
    """Корректный PNG примерно заданного размера (несжимаемые пиксели, zlib уровня 0)."""
    w = 256
    h = max(1, target // (w * 3 + 1))
    raw = b"".join(b"\x00" + rng.randbytes(w * 3) for _ in range(h))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 0)) + chunk(b"IEND", b""))


class Pair:
    def __init__(self, idx: int, base: str, admin: str, cafile: str | None, profile: dict, rng: random.Random):
        self.idx, self.base, self.admin, self.cafile, self.p, self.rng = idx, base, admin, cafile, profile, rng
        self.connect_s: float | None = None
        self.chat_lat_ms: list[float] = []
        self.sent: dict[str, float] = {}
        self.recv: dict[str, int] = {}
        self.errors = 0
        self.requests = 0
        self.sha_bad = 0
        self.images_ok = 0
        self.ready = False
        self.unexpected_close = 0
        self.pending: dict[str, asyncio.Future] = {}

    async def run(self, stop: asyncio.Event, report: ReportDir, tags: dict):
        d, pt = Client(self.base, cafile=self.cafile), Client(self.base, cafile=self.cafile)
        try:
            self.requests += 1
            _, _, r = await d.request("POST", "/api/v1/test/doctor-secret", json_body={},
                                      headers={"Authorization": f"Bearer {self.admin}"})
            await d.doctor_login(r["secret"])
            room = await d.create_room()
            self.requests += 3
            t0 = time.monotonic()
            await pt.join(room["code"])
            wd = await d.ws(f"/api/v1/rooms/{room['room_id']}/events")
            wp = await pt.ws(f"/api/v1/rooms/{room['room_id']}/events")
            await wd.wait_for("hello", 10)
            await wp.wait_for("hello", 10)
            self.connect_s = time.monotonic() - t0
            self.ready = True
            report.event(kind="pair_ready", pair=self.idx, connect_s=round(self.connect_s, 4), **tags)
        except Exception as e:
            self.errors += 1
            report.event(kind="pair_failed", pair=self.idx, reason=type(e).__name__, **tags)
            return
        readers = [asyncio.create_task(self._reader(wd, "doctor", stop)), asyncio.create_task(self._reader(wp, "patient", stop))]
        senders = [asyncio.create_task(self._sender(wd, "doctor", stop)), asyncio.create_task(self._sender(wp, "patient", stop)),
                   asyncio.create_task(self._images(pt, d, room["room_id"], stop))]
        await stop.wait()
        for t in senders:
            t.cancel()
        await asyncio.sleep(1.0)  # дать дойти последним сообщениям
        for t in readers:
            t.cancel()
        try:
            await pt.request("POST", f"/api/v1/rooms/{room['room_id']}/leave", json_body={})
            await d.request("POST", f"/api/v1/rooms/{room['room_id']}/leave", json_body={})
        except Exception:
            self.errors += 1
        for w in (wd, wp):
            await w.close()

    async def _reader(self, ws, role, stop):
        while not stop.is_set():
            try:
                m = await ws.recv_json(None)
            except Exception:
                if not stop.is_set():
                    self.unexpected_close += 1
                return
            if m is None:
                if not stop.is_set():
                    self.unexpected_close += 1
                return
            if m.get("type") in ("ack", "error"):
                fut = self.pending.pop(m["payload"].get("request_id"), None)
                if fut and not fut.done():
                    fut.set_result(m)
                continue
            if m.get("type") == "chat.message" and m["payload"]["author"] != role:
                pl = m["payload"]
                key = pl.get("text", "").split(" ", 1)[0] if pl["kind"] == "text" else pl["file_id"]
                if pl["kind"] == "text" and key in self.sent:
                    self.chat_lat_ms.append((time.monotonic() - self.sent[key]) * 1000)
                self.recv[key] = self.recv.get(key, 0) + 1

    async def _sender(self, ws, role, stop):
        await asyncio.sleep(self.rng.uniform(0, self.p["chat_interval_s"]))
        lo, hi = self.p["chat_bytes"]
        while not stop.is_set():
            tag = uuid.uuid4().hex
            body = tag + " " + "ж" * ((self.rng.randint(lo, hi) - 37) // 2)
            self.sent[tag] = time.monotonic()
            self.requests += 1
            rid = uuid.uuid4().hex
            fut = asyncio.get_running_loop().create_future()
            self.pending[rid] = fut
            try:
                await ws.send_json({"type": "chat.send", "request_id": rid, "payload": {"text": body}})
                r = await asyncio.wait_for(fut, 10)
                if r["type"] != "ack":
                    self.errors += 1
            except asyncio.CancelledError:
                self.sent.pop(tag, None)  # отправка прервана остановкой ступени
                raise
            except Exception:
                self.errors += 1
            await asyncio.sleep(self.p["chat_interval_s"])

    async def _images(self, sender: Client, receiver: Client, room_id: str, stop):
        await asyncio.sleep(self.rng.uniform(0, self.p["image_interval_s"]))
        while not stop.is_set():
            data = png_with_size(self.p["image_bytes"], self.rng)
            sha = hashlib.sha256(data).hexdigest()
            try:
                self.requests += 1
                _, _, r = await sender.request("POST", f"/api/v1/rooms/{room_id}/images",
                                               json_body={"size": len(data), "mime": "image/png", "sha256": sha, "name": "load.png"})
                off = 0
                while off < len(data):
                    self.requests += 1
                    _, _, rr = await sender.request("PUT", f"/api/v1/rooms/{room_id}/images/{r['file_id']}",
                                                    body=data[off:off + r["chunk_bytes"]],
                                                    headers={"Upload-Offset": str(off), "Content-Type": "application/octet-stream"})
                    off = rr["next_offset"]
                self.requests += 1
                _, _, body = await receiver.request("GET", f"/api/v1/rooms/{room_id}/images/{r['file_id']}")
                if hashlib.sha256(body).hexdigest() != sha:
                    self.sha_bad += 1
                else:
                    self.images_ok += 1
            except Exception as e:
                if getattr(e, "status", 0) not in (409, 413):
                    self.errors += 1
            await asyncio.sleep(self.p["image_interval_s"])


async def run_step(base: str, admin: str, n: int, profile: dict, report: ReportDir, *, repeat: int, placement: str,
                   cafile: str | None = None, stabilize_s: float | None = None, measure_s: float | None = None) -> StepResult:
    th = profile["thresholds"]
    rng = random.Random(profile["seed"] + n * 1000 + repeat)
    tags = {"series": "A", "placement": placement, "repeat": repeat, "target_n": n}
    stop = asyncio.Event()
    pairs = [Pair(i, base, admin, cafile, profile, rng) for i in range(n)]
    tasks = []
    for p in pairs:
        tasks.append(asyncio.create_task(p.run(stop, report, tags)))
        await asyncio.sleep(1.0 / profile["ramp_pairs_per_s"])
    stab = profile["stabilize_s"] if stabilize_s is None else stabilize_s
    meas = profile["measure_s"] if measure_s is None else measure_s
    await asyncio.sleep(stab)
    for p in pairs:  # учитывать только контрольный интервал
        p.chat_lat_ms.clear()
    t_end = time.monotonic() + meas
    while time.monotonic() < t_end:
        await asyncio.sleep(1.0)
        ready = sum(1 for p in pairs if p.ready)
        report.sample(**tags, actual_n=ready, pair="all", metric="pairs_ready", value=ready)
    stop.set()
    await asyncio.gather(*tasks, return_exceptions=True)

    connect = [p.connect_s for p in pairs if p.connect_s is not None]
    lat = [x for p in pairs for x in p.chat_lat_ms]
    lost = sum(1 for p in pairs for k in p.sent if k not in p.recv)
    dup = sum(1 for p in pairs for k, v in p.recv.items() if v > 1)
    errors = sum(p.errors for p in pairs)
    reqs = sum(p.requests for p in pairs) or 1
    for p in pairs:
        for x in p.chat_lat_ms:
            report.sample(**tags, actual_n=n, pair=p.idx, metric="chat_ms", value=round(x, 2))
        if p.connect_s is not None:
            report.sample(**tags, actual_n=n, pair=p.idx, metric="connect_s", value=round(p.connect_s, 4))
    ok_pairs = [p for p in pairs if p.ready and p.unexpected_close == 0
                and (pct(p.chat_lat_ms, 95) or 0) <= th["chat_p95_ms"] and (p.connect_s or 99) <= th["connect_p95_s"] * 2]
    violated = []
    if len([p for p in pairs if p.ready]) < n or any(p.unexpected_close for p in pairs):
        violated.append("активность пар")
    if (pct(connect, 95) or 99) > th["connect_p95_s"]:
        violated.append("подключение p95")
    if (pct(lat, 95) or 0) > th["chat_p95_ms"]:
        violated.append("чат p95")
    if lost or dup or sum(p.sha_bad for p in pairs):
        violated.append("потери/дубли/SHA-256")
    if errors / reqs >= th["unexpected_error_rate"]:
        violated.append("доля ошибок")
    worst = max(pairs, key=lambda p: pct(p.chat_lat_ms, 95) or 0)
    row = {**tags, "actual_ok_n": len(ok_pairs), "passed": not violated, "violated": "; ".join(violated),
           "connect_p50_s": pct(connect, 50), "connect_p95_s": pct(connect, 95), "connect_p99_s": pct(connect, 99),
           "chat_p50_ms": pct(lat, 50), "chat_p95_ms": pct(lat, 95), "chat_p99_ms": pct(lat, 99), "chat_n": len(lat),
           "chat_lost": lost, "chat_dup": dup, "sha_bad": sum(p.sha_bad for p in pairs), "errors": errors, "requests": reqs,
           "worst_pair": worst.idx}
    report.summary(row)
    return StepResult(not violated, violated, row)
