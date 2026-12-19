"""Журнал событий комнаты: порядковые номера, восстановление по курсору,
идемпотентность клиентских команд по request_id (раздел 5.1)."""
from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from typing import Any

# Типы событий, которые доставляются с номером и воспроизводятся после разрыва.
DURABLE_TYPES = {
    "chat.message",
    "chat.upload",
    "transcript.segment",
    "transcript.gap",
    "transcript.state",
    "consent.state",
    "face.state",
    "participant.state",
    "room.warning",
    "room.state",
}


def payload_digest(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


class RequestConflict(Exception):
    """Повтор request_id с другим содержимым → 409."""


class EventLog:
    def __init__(self, room_id: str, epoch: int, max_events: int = 20000, max_requests: int = 5000):
        self.room_id = room_id
        self.epoch = epoch
        self.seq = 0
        self.events: list[dict] = []
        self.max_events = max_events
        self._requests: "OrderedDict[tuple[str, str], tuple[str, Any]]" = OrderedDict()
        self.max_requests = max_requests

    def make(self, type_: str, payload: dict, *, durable: bool | None = None, run_id: str | None = None) -> dict:
        durable = (type_ in DURABLE_TYPES) if durable is None else durable
        ev: dict[str, Any] = {"v": 1, "type": type_, "room_id": self.room_id, "epoch": self.epoch,
                              "payload": payload}
        if run_id is not None:
            ev["run_id"] = run_id
        if durable:
            self.seq += 1
            ev["event_id"] = self.seq
            self.events.append(ev)
            if len(self.events) > self.max_events:
                del self.events[: len(self.events) - self.max_events]
        return ev

    def since(self, cursor: int) -> list[dict]:
        if cursor >= self.seq:
            return []
        # события упорядочены по event_id; простой линейный срез достаточен
        return [e for e in self.events if e["event_id"] > cursor]

    # ---- идемпотентность
    def check_request(self, actor: str, request_id: str, payload: Any) -> Any | None:
        """Вернуть сохранённый ответ для повтора или None для нового запроса."""
        key = (actor, request_id)
        if key not in self._requests:
            return None
        digest, result = self._requests[key]
        if digest != payload_digest(payload):
            raise RequestConflict(request_id)
        return result

    def remember_request(self, actor: str, request_id: str, payload: Any, result: Any) -> None:
        self._requests[(actor, request_id)] = (payload_digest(payload), result)
        while len(self._requests) > self.max_requests:
            self._requests.popitem(last=False)
