"""Доставка событий подключённым клиентам с очередью на каждое соединение."""
from __future__ import annotations

import asyncio
import json
import logging

log = logging.getLogger("svyaz.hub")


class Conn:
    def __init__(self, ws, role: str, kind: str = "events", maxsize: int = 512):
        self.ws = ws
        self.role = role
        self.kind = kind
        self.q: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        self.closed = False
        self.closing = False
        self.task: asyncio.Task | None = None
        self.face_last = 0.0

    def start(self) -> None:
        self.task = asyncio.create_task(self._writer())

    async def _writer(self) -> None:
        try:
            while True:
                item = await self.q.get()
                if item is None:
                    break
                if isinstance(item, tuple) and item[0] == "close":
                    try:
                        await self.ws.close(code=item[1], reason=item[2])
                    except Exception:
                        pass
                    break
                await self.ws.send_text(item)
        except Exception:
            pass
        finally:
            self.closed = True

    def send(self, event: dict) -> bool:
        if self.closed or self.closing:
            return False
        durable = "event_id" in event
        try:
            self.q.put_nowait(json.dumps(event, ensure_ascii=False, separators=(",", ":")))
            return True
        except asyncio.QueueFull:
            if durable:
                # Клиент не успевает: закрываем, он переподключится и получит события по курсору.
                self.close(4008, "slow consumer")
            return False

    def close(self, code: int = 1000, reason: str = "") -> None:
        if self.closed or self.closing:
            return
        self.closing = True
        while not self.q.empty():
            try:
                self.q.get_nowait()
            except asyncio.QueueEmpty:
                break
        self.q.put_nowait(("close", code, reason))
