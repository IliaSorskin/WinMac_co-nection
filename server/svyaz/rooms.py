"""Комнаты, сессии и жизненный цикл (раздел 4.1)."""
from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Callable

from .config import Config
from .eventlog import EventLog
from .util import new_id, new_room_code, new_secret, normalize_code

log = logging.getLogger("svyaz.rooms")

DOCTOR = "doctor"
PATIENT = "patient"
ROLE_LABEL = {DOCTOR: "Врач", PATIENT: "Пациент"}


class RoomError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass
class Session:
    sid: str
    role: str
    csrf: str
    created: float
    room_id: str | None = None
    epoch: int | None = None
    valid: bool = True

    def public(self) -> dict:
        return {"role": self.role, "room_id": self.room_id, "epoch": self.epoch}


@dataclass
class Presence:
    online: bool = False
    last_seen: float = 0.0
    offline_since: float | None = None
    connections: set = field(default_factory=set)


class Room:
    def __init__(self, cfg: Config, doctor: Session, code: str):
        self.cfg = cfg
        self.room_id = new_id("room")
        self.code = code
        self.created = time.monotonic()
        self.created_wall = time.time()
        self.expires = self.created + cfg.get("rooms", "ttl_seconds", 3600)
        self.warned = False
        self.closed = False
        self.doctor = doctor
        self.patient: Session | None = None
        self.epoch = 0
        self.pair_started_wall_ms: float | None = None
        self.presence: dict[str, Presence] = {DOCTOR: Presence(), PATIENT: Presence()}
        self.log = EventLog(self.room_id, self.epoch)
        self.consent: dict[str, bool] = {"transcript": False, "face": False}
        self.transcript: dict[str, Any] = {"status": "off", "run_id": None, "requested": False}
        self.face_requested = False
        self.chat = None  # ChatState, назначается app
        self.listeners: list[Callable[[str, "Room"], None]] = []

    # ---- состояние
    def participant(self, role: str) -> Session | None:
        return self.doctor if role == DOCTOR else self.patient

    def is_member(self, sess: Session) -> bool:
        if self.closed or not sess.valid or sess.room_id != self.room_id:
            return False
        if sess.role == DOCTOR:
            return sess is self.doctor
        return sess is self.patient and sess.epoch == self.epoch

    def paired(self) -> bool:
        return self.patient is not None

    def seconds_left(self) -> int:
        return max(0, int(self.expires - time.monotonic()))

    def state_for(self, sess: Session) -> dict:
        p = self.presence
        return {
            "room_id": self.room_id,
            "role": sess.role,
            "epoch": self.epoch,
            "code": self.code if sess.role == DOCTOR else None,
            "cursor": self.log.seq,
            "seconds_left": self.seconds_left(),
            "paired": self.paired(),
            "pair_started_ms": self.pair_started_wall_ms,
            "participants": {
                DOCTOR: {"present": True, "online": p[DOCTOR].online},
                PATIENT: {"present": self.patient is not None, "online": p[PATIENT].online},
            },
            "consent": dict(self.consent),
            "transcript": {"status": self.transcript["status"], "run_id": self.transcript["run_id"],
                           "requested": self.transcript["requested"]},
            "face_requested": self.face_requested,
            "csrf": sess.csrf,
        }


class JoinLimiter:
    """Не более N неудачных попыток входа с одного адреса за минуту (R2)."""

    def __init__(self, per_minute: int):
        self.per_minute = per_minute
        self.fails: dict[str, deque] = defaultdict(deque)

    def blocked(self, ip: str) -> bool:
        q = self.fails[ip]
        now = time.monotonic()
        while q and now - q[0] > 60:
            q.popleft()
        if not q:
            self.fails.pop(ip, None)
        return len(q) >= self.per_minute

    def fail(self, ip: str) -> None:
        self.fails[ip].append(time.monotonic())


class RoomManager:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.sessions: dict[str, Session] = {}
        self.rooms: dict[str, Room] = {}
        self.codes: dict[str, str] = {}
        self.doctor_secrets: set[str] = set()
        self.limiter = JoinLimiter(cfg.get("rooms", "join_failures_per_minute", 5))
        self.on_room_closed: list[Callable[[Room, str], None]] = []
        self.on_epoch_change: list[Callable[[Room, int], None]] = []
        self.on_patient_joined: list[Callable[[Room], None]] = []

    # ---- врач
    def issue_doctor_secret(self) -> str:
        s = new_secret(24)
        self.doctor_secrets.add(s)
        return s

    def redeem_doctor_secret(self, secret: str) -> Session:
        if not isinstance(secret, str) or secret not in self.doctor_secrets:
            raise RoomError(401, "bad_secret", "Секрет врача недействителен или уже использован")
        self.doctor_secrets.discard(secret)
        return self._new_session(DOCTOR)

    def _new_session(self, role: str) -> Session:
        sess = Session(sid=new_secret(32), role=role, csrf=new_secret(16), created=time.monotonic())
        self.sessions[sess.sid] = sess
        return sess

    def session(self, sid: str | None) -> Session | None:
        if not sid:
            return None
        s = self.sessions.get(sid)
        return s if s and s.valid else None

    def invalidate(self, sess: Session) -> None:
        sess.valid = False
        self.sessions.pop(sess.sid, None)

    # ---- комнаты
    def active_rooms(self) -> int:
        return sum(1 for r in self.rooms.values() if not r.closed)

    def active_pairs(self) -> int:
        return sum(1 for r in self.rooms.values() if not r.closed and r.patient is not None)

    def create_room(self, doctor: Session) -> Room:
        if doctor.role != DOCTOR:
            raise RoomError(403, "forbidden", "Создать комнату может только врач")
        if doctor.room_id and doctor.room_id in self.rooms and not self.rooms[doctor.room_id].closed:
            return self.rooms[doctor.room_id]
        if self.active_rooms() >= self.cfg.get("rooms", "max_rooms", 1000):
            raise RoomError(503, "rooms_exhausted", "Достигнут предел числа комнат, попробуйте позже")
        for _ in range(100):
            code = new_room_code()
            if code not in self.codes:
                break
        else:  # pragma: no cover
            raise RoomError(503, "codes_exhausted", "Не удалось выдать код комнаты")
        room = Room(self.cfg, doctor, code)
        doctor.room_id = room.room_id
        doctor.epoch = room.epoch
        self.rooms[room.room_id] = room
        self.codes[code] = room.room_id
        return room

    def join(self, raw_code: str, ip: str) -> tuple[Room, Session]:
        if self.limiter.blocked(ip):
            raise RoomError(429, "too_many_attempts", "Слишком много неудачных попыток. Подождите минуту")
        code = normalize_code(raw_code)
        if code is None:
            self.limiter.fail(ip)
            raise RoomError(400, "bad_code", "Код должен состоять из 6 символов 0–9 и A–F")
        room_id = self.codes.get(code)
        room = self.rooms.get(room_id) if room_id else None
        if room is None or room.closed:
            self.limiter.fail(ip)
            raise RoomError(404, "unknown_room", "Комната с таким кодом не найдена или закрыта")
        if room.seconds_left() <= 0:
            self.limiter.fail(ip)
            raise RoomError(404, "expired", "Срок действия комнаты истёк")
        if room.patient is not None:
            self.limiter.fail(ip)
            raise RoomError(409, "occupied", "В комнате уже есть пациент")
        # Критическая секция без await: два одновременных запроса не пройдут оба.
        sess = self._new_session(PATIENT)
        old_epoch = room.epoch
        room.epoch += 1
        room.log = EventLog(room.room_id, room.epoch)
        room.patient = sess
        room.pair_started_wall_ms = time.time() * 1000.0
        room.consent = {"transcript": False, "face": False}
        room.transcript = {"status": "off", "run_id": None, "requested": False}
        room.face_requested = False
        room.presence[PATIENT] = Presence()
        sess.room_id = room.room_id
        sess.epoch = room.epoch
        room.doctor.epoch = room.epoch
        for cb in self.on_epoch_change:
            cb(room, old_epoch)
        for cb in self.on_patient_joined:
            cb(room)
        return room, sess

    def leave(self, sess: Session, reason: str = "leave") -> Room | None:
        room = self.rooms.get(sess.room_id or "")
        if room is None or room.closed:
            if sess.role == PATIENT:
                self.invalidate(sess)
            return None
        if sess.role == DOCTOR and sess is room.doctor:
            self.close_room(room, reason)
            return room  # врач сохраняет локальную авторизацию для новой комнаты
        if sess.role == PATIENT and sess is room.patient:
            self._drop_patient(room, reason)
        self.invalidate(sess)
        return room

    def _drop_patient(self, room: Room, reason: str) -> None:
        patient = room.patient
        room.patient = None
        room.pair_started_wall_ms = None
        old = room.epoch
        room.epoch += 1  # данные прошлого сеанса недоступны новому
        room.log = EventLog(room.room_id, room.epoch)
        room.consent = {"transcript": False, "face": False}
        room.transcript = {"status": "off", "run_id": None, "requested": False}
        room.face_requested = False
        room.presence[PATIENT] = Presence()
        room.doctor.epoch = room.epoch
        if patient is not None:
            self.invalidate(patient)
        for cb in self.on_epoch_change:
            cb(room, old)

    def close_room(self, room: Room, reason: str) -> None:
        if room.closed:
            return
        room.closed = True
        self.codes.pop(room.code, None)
        for cb in self.on_room_closed:
            cb(room, reason)
        # полномочия в комнате аннулируются у обоих; пациентская сессия уничтожается,
        # врач остаётся авторизованным, но больше не связан с комнатой
        if room.patient is not None:
            self.invalidate(room.patient)
        room.doctor.room_id = None
        room.doctor.epoch = None
        self.rooms.pop(room.room_id, None)

    def get_room(self, room_id: str) -> Room:
        room = self.rooms.get(room_id)
        if room is None or room.closed:
            raise RoomError(404, "unknown_room", "Комната не найдена")
        return room

    def require_member(self, room_id: str, sess: Session | None) -> Room:
        if sess is None:
            raise RoomError(401, "no_session", "Сессия отсутствует или истекла")
        room = self.get_room(room_id)
        if not room.is_member(sess):
            raise RoomError(403, "forbidden", "Нет доступа к этой комнате")
        return room

    # ---- присутствие (R4)
    def touch(self, room: Room, role: str) -> bool:
        """Отметить активность. Вернуть True, если участник вернулся из офлайна."""
        pr = room.presence[role]
        pr.last_seen = time.monotonic()
        came_back = not pr.online
        pr.online = True
        pr.offline_since = None
        return came_back

    def sweep(self, now: float | None = None) -> list[tuple[str, Room, str]]:
        """Периодическая проверка: срок, обрыв, резерв. Возвращает действия."""
        now = time.monotonic() if now is None else now
        actions: list[tuple[str, Room, str]] = []
        offline_after = self.cfg.get("rooms", "offline_after_seconds", 15)
        reserve = self.cfg.get("rooms", "reserve_seconds", 30)
        warn_before = self.cfg.get("rooms", "warn_before_seconds", 300)
        for room in list(self.rooms.values()):
            if room.closed:
                continue
            if now >= room.expires:
                self.close_room(room, "expired")
                actions.append(("closed", room, "expired"))
                continue
            if not room.warned and room.expires - now <= warn_before:
                room.warned = True
                actions.append(("warn", room, ""))
            for role in (DOCTOR, PATIENT):
                if role == PATIENT and room.patient is None:
                    continue
                pr = room.presence[role]
                if pr.last_seen == 0.0:
                    # ещё не подключался: отсчитываем от создания/входа
                    pr.last_seen = now
                    continue
                if pr.online and not pr.connections and now - pr.last_seen > offline_after:
                    pr.online = False
                    pr.offline_since = now
                    actions.append(("offline", room, role))
                elif pr.online and pr.connections and now - pr.last_seen > offline_after:
                    pr.online = False
                    pr.offline_since = now
                    actions.append(("offline", room, role))
                elif not pr.online and pr.offline_since is not None and now - pr.offline_since > reserve:
                    if role == DOCTOR:
                        self.close_room(room, "doctor_timeout")
                        actions.append(("closed", room, "doctor_timeout"))
                        break
                    self._drop_patient(room, "patient_timeout")
                    actions.append(("patient_dropped", room, "patient_timeout"))
        return actions
