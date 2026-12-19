"""HTTP/WSS-сервис «Связь» на Starlette (разделы 4, 5).

Права на каждое действие проверяются на сервере по сессии из cookie:
выбор роли в интерфейсе сам по себе прав не даёт."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import secrets
import time
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocket, WebSocketDisconnect

from . import __version__
from .chat import ChatState
from .config import ROOT, Config
from .eventlog import RequestConflict
from .hub import Conn
from .metrics import Metrics
from .rooms import DOCTOR, PATIENT, Room, RoomError, RoomManager, Session
from .speech.service import SpeechService

log = logging.getLogger("svyaz.app")

COOKIE = "svyaz_sid"
WEB_DIST = ROOT / "web" / "dist"
WEB_VENDOR = ROOT / "web" / "vendor"
MODELS = ROOT / "models"
SAFE_NAME = re.compile(r"[^\w\s.\-()]+", re.UNICODE)

CSP = ("default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; "
       "connect-src 'self' ws: wss:; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self' blob:; "
       "style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")


def err(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status,
                        headers={"Cache-Control": "no-store"})


def ok(data: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})


class SecurityMiddleware:
    """Origin, CSRF, no-store и заголовки безопасности для всех ответов."""

    def __init__(self, app, state: "AppState"):
        self.app = app
        self.state = state

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope.get("headers", [])}
        origin = headers.get("origin")
        path = scope.get("path", "")
        if scope["type"] == "websocket":
            if not self.state.origin_allowed(origin, headers.get("host")):
                await send({"type": "websocket.close", "code": 4003})
                return
            return await self.app(scope, receive, send)
        method = scope.get("method", "GET")
        if method not in ("GET", "HEAD", "OPTIONS") and path.startswith("/api/"):
            if not self.state.origin_allowed(origin, headers.get("host")):
                resp = err(403, "bad_origin", "Запрос с недопустимого источника отклонён")
                return await resp(scope, receive, send)
            sess = self.state.rooms.session(_cookie(headers.get("cookie", "")))
            if sess is not None and path not in ("/api/v1/doctor/session", "/api/v1/join"):
                if not secrets.compare_digest(headers.get("x-csrf-token", ""), sess.csrf):
                    resp = err(403, "bad_csrf", "Нет токена защиты от подделки запроса")
                    return await resp(scope, receive, send)

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                hs = list(message.get("headers", []))
                names = {k.lower() for k, _ in hs}
                extra = [(b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer"),
                         (b"content-security-policy", CSP.encode()),
                         (b"permissions-policy", b"camera=(self), microphone=(self), speaker-selection=(self)")]
                if path.startswith("/api/") and b"cache-control" not in names:
                    extra.append((b"cache-control", b"no-store"))
                if self.state.tls:
                    extra.append((b"strict-transport-security", b"max-age=31536000"))
                message["headers"] = hs + [(k, v) for k, v in extra if k not in names]
            await send(message)

        return await self.app(scope, receive, send_wrapper)


def _cookie(raw: str) -> str | None:
    for part in raw.split(";"):
        k, _, v = part.strip().partition("=")
        if k == COOKIE:
            return v
    return None


class AppState:
    def __init__(self, cfg: Config, *, asr=None, anonymizer=None, tls: bool = False):
        self.cfg = cfg
        self.tls = tls
        self.metrics = Metrics()
        self.rooms = RoomManager(cfg)
        self.admin_token = secrets.token_urlsafe(24)
        self.allowed_origins: set[str] = set(cfg.get("server", "allowed_origins", []) or [])
        if asr is None:
            from .speech.asr import WhisperPool
            asr = WhisperPool(cfg["speech"])
        if anonymizer is None:
            from .speech.anonymizer import OllamaAnonymizer
            anonymizer = OllamaAnonymizer(cfg["anonymizer"])
        self.speech = SpeechService(cfg["speech"], self._publish_speech, asr, anonymizer, self.metrics)
        self.rooms.on_epoch_change.append(self._epoch_changed)
        self.rooms.on_room_closed.append(self._room_closed)
        self.rooms.on_patient_joined.append(self._patient_joined)
        self._tasks: list[asyncio.Task] = []

    # ---- источники
    def origin_allowed(self, origin: str | None, host: str | None) -> bool:
        if origin is None:
            # Браузер всегда присылает Origin для WebSocket и изменяющих запросов.
            return False
        if origin in self.allowed_origins:
            return True
        if host:
            scheme = "https" if self.tls else "http"
            return origin == f"{scheme}://{host}"
        return False

    # ---- жизненный цикл
    async def startup(self) -> None:
        self._tasks.append(asyncio.create_task(self._sweeper()))
        self._tasks.append(asyncio.create_task(self.speech.start()))

    async def shutdown(self) -> None:
        for t in self._tasks:
            t.cancel()
        for room in list(self.rooms.rooms.values()):
            self.rooms.close_room(room, "shutdown")
        await self.speech.close()

    async def _sweeper(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            try:
                self._sweep_once()
            except Exception:  # pragma: no cover
                log.exception("sweep failed")

    def _sweep_once(self) -> None:
        for action, room, info in self.rooms.sweep():
            if action == "offline":
                self.broadcast(room, "participant.state", {"role": info, "online": False,
                                                          "present": room.participant(info) is not None})
                run = self.speech.current_run(room.room_id)
                if run and info in run.streams:
                    self.speech.close_track(run.streams[info], flush=True)
            elif action == "warn":
                self.broadcast(room, "room.warning", {"seconds_left": room.seconds_left(),
                                                     "message": "Комната закроется через 5 минут"})
        m = self.metrics
        m.gauge("rooms_active", self.rooms.active_rooms())
        m.gauge("pairs_active", self.rooms.active_pairs())
        m.gauge("ws_connections", sum(len(r.presence[x].connections) for r in self.rooms.rooms.values()
                                      for x in (DOCTOR, PATIENT)))

    # ---- обратные вызовы комнат
    def _epoch_changed(self, room: Room, old_epoch: int) -> None:
        self.speech.forget_epoch(room.room_id, old_epoch)
        if room.chat is not None:
            room.chat.clear()
        room.chat = ChatState(self.cfg, room.epoch)
        # окно врача очищает чат, черновики, картинки и транскрипт прошлого сеанса
        for c in list(room.presence[DOCTOR].connections):
            c.send({"v": 1, "type": "session.reset", "room_id": room.room_id, "epoch": room.epoch,
                    "payload": {"state": room.state_for(room.doctor)}})
        for c in list(room.presence[PATIENT].connections):
            c.close(4001, "session ended")
        room.presence[PATIENT].connections.clear()

    def _patient_joined(self, room: Room) -> None:
        self.metrics.inc("patients_joined")

    def _room_closed(self, room: Room, reason: str) -> None:
        self.speech.drop_room(room.room_id)
        if room.chat is not None:
            room.chat.clear()
        ev = {"v": 1, "type": "room.closed", "room_id": room.room_id, "epoch": room.epoch,
              "payload": {"reason": reason}}
        for role in (DOCTOR, PATIENT):
            for c in list(room.presence[role].connections):
                c.send(ev)
                c.close(4002, "room closed")
            room.presence[role].connections.clear()
        self.metrics.inc(f"rooms_closed_{reason}")

    # ---- рассылка
    def broadcast(self, room: Room, type_: str, payload: dict, *, roles=(DOCTOR, PATIENT),
                  run_id: str | None = None, durable: bool | None = None, exclude: Conn | None = None) -> dict:
        ev = room.log.make(type_, payload, durable=durable, run_id=run_id)
        for role in roles:
            for c in list(room.presence[role].connections):
                if c is not exclude:
                    c.send(ev)
        return ev

    def _publish_speech(self, room_id: str, epoch: int, run_id: str, type_: str, payload: dict) -> None:
        room = self.rooms.rooms.get(room_id)
        if room is None or room.closed or room.epoch != epoch or room.transcript.get("run_id") != run_id:
            self.metrics.inc("speech_late_discarded")
            return
        self.broadcast(room, type_, payload, run_id=run_id)

    def health(self, detailed: bool) -> dict:
        sp = self.speech.status()
        base = {"status": "ok", "version": __version__, "speech_ready": sp["ready"]}
        if not detailed:
            return base
        base.update({"speech": sp, "rooms": self.rooms.active_rooms(), "pairs": self.rooms.active_pairs(),
                     "face_model": (MODELS / "face_landmarker.task").exists(),
                     "face_wasm": (WEB_VENDOR / "tasks-vision" / "vision_bundle.mjs").exists(),
                     "test_sources": bool(self.cfg.get("testing", "test_sources", False))})
        return base


# =====================================================================
# HTTP

def _state(request) -> AppState:
    return request.app.state.svyaz


def _session(request) -> Session | None:
    return _state(request).rooms.session(request.cookies.get(COOKIE))


def _set_cookie(resp: Response, st: AppState, sess: Session) -> None:
    resp.set_cookie(COOKIE, sess.sid, httponly=True, secure=st.tls, samesite="strict", path="/",
                    max_age=st.cfg.get("rooms", "ttl_seconds", 3600) + 600)


async def _json(request: Request, limit: int = 16384) -> dict:
    body = await request.body()
    if len(body) > limit:
        raise RoomError(413, "body_too_large", "Слишком большой запрос")
    ctype = request.headers.get("content-type", "")
    if not ctype.startswith("application/json"):
        raise RoomError(400, "bad_content_type", "Ожидается JSON")
    try:
        data = json.loads(body or b"{}")
    except json.JSONDecodeError as e:
        raise RoomError(400, "bad_json", "Некорректный JSON") from e
    if not isinstance(data, dict):
        raise RoomError(400, "bad_json", "Ожидается объект JSON")
    return data


def handle_errors(fn):
    async def wrapper(request):
        try:
            return await fn(request)
        except RoomError as e:
            _state(request).metrics.inc(f"http_{e.status}")
            return err(e.status, e.code, e.message)
    wrapper.__name__ = fn.__name__
    return wrapper


async def index(request):
    f = WEB_DIST / "index.html"
    if not f.exists():
        return PlainTextResponse("Клиент не собран: запустите setup-web", status_code=503)
    return FileResponse(f, headers={"Cache-Control": "no-store"})


@handle_errors
async def client_config(request):
    st = _state(request)
    c = st.cfg
    return ok({
        "version": __version__,
        "test_sources": bool(c.get("testing", "test_sources", False)),
        "public_url": c.get("server", "public_url", ""),
        "limits": {k: c["chat"][k] for k in ("max_text_bytes", "max_image_bytes", "max_images_per_session",
                                               "max_session_image_bytes", "upload_chunk_bytes")},
        "heartbeat_seconds": c.get("rooms", "heartbeat_seconds", 5),
        "face_max_hz": c.get("face", "max_update_hz", 12),
        "face_available": (MODELS / "face_landmarker.task").exists()
        and (WEB_VENDOR / "tasks-vision" / "vision_bundle.mjs").exists(),
        "speech": st.speech.status(),
    })


@handle_errors
async def doctor_session(request):
    st = _state(request)
    data = await _json(request)
    sess = st.rooms.redeem_doctor_secret(data.get("secret", ""))
    resp = ok({"role": DOCTOR, "csrf": sess.csrf})
    _set_cookie(resp, st, sess)
    return resp


@handle_errors
async def test_doctor_session(request):
    """Массовый выпуск сессий врача для нагрузочного стенда (только при bulk_sessions)."""
    st = _state(request)
    if not st.cfg.get("testing", "bulk_sessions", False):
        raise RoomError(404, "not_found", "Не найдено")
    if not secrets.compare_digest(request.headers.get("authorization", ""), f"Bearer {st.admin_token}"):
        raise RoomError(403, "forbidden", "Нужен токен администратора стенда")
    secret = st.rooms.issue_doctor_secret()
    return ok({"secret": secret})


@handle_errors
async def get_session(request):
    sess = _session(request)
    if sess is None:
        raise RoomError(401, "no_session", "Сессия отсутствует или истекла")
    return ok({"role": sess.role, "room_id": sess.room_id, "csrf": sess.csrf})


@handle_errors
async def create_room(request):
    st = _state(request)
    sess = _session(request)
    if sess is None:
        raise RoomError(401, "no_session", "Войдите как врач")
    room = st.rooms.create_room(sess)
    if room.chat is None:
        room.chat = ChatState(st.cfg, room.epoch)
    st.metrics.inc("rooms_created")
    return ok({"room_id": room.room_id, "code": room.code, "expires_in": room.seconds_left(),
               "patient_url": st.cfg.get("server", "public_url", "")}, 201)


@handle_errors
async def join(request):
    st = _state(request)
    data = await _json(request)
    ip = request.client.host if request.client else "?"
    existing = _session(request)
    if existing is not None and existing.role == DOCTOR:
        raise RoomError(409, "already_doctor", "В этом окне уже открыт сеанс врача; используйте другой профиль браузера")
    t0 = time.perf_counter()
    room, sess = st.rooms.join(data.get("code", ""), ip)
    if existing is not None and existing.role == PATIENT:
        st.rooms.leave(existing, "rejoin")
    st.metrics.observe("join_ms", (time.perf_counter() - t0) * 1000)
    # уведомить врача
    st.broadcast(room, "participant.state", {"role": PATIENT, "present": True, "online": False}, roles=(DOCTOR,))
    resp = ok({"room_id": room.room_id, "role": PATIENT, "csrf": sess.csrf, "epoch": room.epoch})
    _set_cookie(resp, st, sess)
    return resp


@handle_errors
async def room_state(request):
    st = _state(request)
    room = st.rooms.require_member(request.path_params["id"], _session(request))
    return ok(room.state_for(_session(request)))


@handle_errors
async def leave(request):
    st = _state(request)
    sess = _session(request)
    if sess is None:
        return ok({"left": True})  # повтор не меняет другой сеанс
    if sess.room_id != request.path_params["id"]:
        raise RoomError(403, "forbidden", "Нет доступа к этой комнате")
    room = st.rooms.rooms.get(sess.room_id)
    role = sess.role
    st.rooms.leave(sess, "leave")
    if room is not None and role == PATIENT and not room.closed:
        st.broadcast(room, "participant.state", {"role": PATIENT, "present": False, "online": False},
                     roles=(DOCTOR,))
    resp = ok({"left": True})
    if role == PATIENT:
        resp.delete_cookie(COOKIE, path="/")
    return resp


def _need_pair(room: Room) -> None:
    if room.patient is None:
        raise RoomError(409, "no_partner", "Собеседник ещё не подключился")


@handle_errors
async def reserve_image(request):
    st = _state(request)
    sess = _session(request)
    room = st.rooms.require_member(request.path_params["id"], sess)
    _need_pair(room)
    data = await _json(request)
    name = SAFE_NAME.sub("_", str(data.get("name", "image")))[:100] or "image"
    up = room.chat.reserve(sess.role, data.get("size"), data.get("mime"), data.get("sha256"))
    up.info = {"name": name}
    st.metrics.inc("images_reserved")
    return ok({"file_id": up.file_id, "next_offset": 0, "chunk_bytes": st.cfg.get("chat", "upload_chunk_bytes")}, 201)


@handle_errors
async def put_image(request):
    st = _state(request)
    sess = _session(request)
    room = st.rooms.require_member(request.path_params["id"], sess)
    try:
        offset = int(request.headers.get("upload-offset", "-1"))
    except ValueError:
        raise RoomError(400, "bad_offset", "Нужен заголовок Upload-Offset")
    data = await request.body()
    file_id = request.path_params["file_id"]
    name = (room.chat.get(file_id).info or {}).get("name", "image")
    epoch = room.epoch
    up = room.chat.put_chunk(sess.role, file_id, offset, data)
    if up.done and not getattr(up, "announced", False):
        if room.epoch != epoch:  # pragma: no cover
            raise RoomError(409, "stale", "Сеанс сменился")
        up.announced = True
        info = dict(up.info)
        payload = {"message_id": up.file_id, "kind": "image", "author": sess.role, "ts": time.time() * 1000,
                   "file_id": up.file_id, "mime": info["mime"], "size": up.size, "sha256": up.sha256,
                   "width": info["width"], "height": info["height"], "preview": info["preview"], "name": name}
        up.info["name"] = name
        st.broadcast(room, "chat.message", payload)
        st.metrics.inc("images_delivered")
    return ok({"next_offset": up.offset, "done": up.done})


@handle_errors
async def get_image(request):
    st = _state(request)
    sess = _session(request)
    room = st.rooms.require_member(request.path_params["id"], sess)
    up = room.chat.get(request.path_params["file_id"])
    if not up.done:
        if up.owner != sess.role:
            raise RoomError(404, "unknown_file", "Файл не найден")
        return ok({"next_offset": up.offset, "done": False})
    if request.query_params.get("status") == "1":
        return ok({"next_offset": up.offset, "done": True})
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    if request.query_params.get("download") == "1" or not up.info.get("preview"):
        ext = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp",
               "image/bmp": "bmp", "image/heic": "heic"}.get(up.info["mime"], "bin")
        headers["Content-Disposition"] = f'attachment; filename="image.{ext}"'
    return Response(bytes(up.buf), media_type=up.info["mime"], headers=headers)


@handle_errors
async def cancel_image(request):
    st = _state(request)
    sess = _session(request)
    room = st.rooms.require_member(request.path_params["id"], sess)
    room.chat.cancel(sess.role, request.path_params["file_id"])
    return ok({"cancelled": True})


def _admin(request) -> bool:
    st = _state(request)
    return secrets.compare_digest(request.headers.get("authorization", ""), f"Bearer {st.admin_token}")


async def health(request):
    st = _state(request)
    return ok(st.health(_admin(request)))


async def metrics(request):
    st = _state(request)
    if not _admin(request):
        return err(403, "forbidden", "Метрики доступны только администратору стенда")
    snap = st.metrics.snapshot()
    snap["speech"] = st.speech.status()
    return ok(snap)


# =====================================================================
# WebSocket событий

async def events_ws(ws: WebSocket):
    st: AppState = ws.app.state.svyaz
    sess = st.rooms.session(ws.cookies.get(COOKIE))
    room_id = ws.path_params["id"]
    try:
        room = st.rooms.require_member(room_id, sess)
    except RoomError as e:
        # принять и закрыть с кодом причины: браузер различит отказ и не будет переподключаться
        await ws.accept()
        await ws.close(code=4000 + {401: 1, 403: 3, 404: 4}.get(e.status, 0))
        return
    if st.rooms.active_rooms() and sum(len(r.presence[x].connections) for r in st.rooms.rooms.values()
                                       for x in (DOCTOR, PATIENT)) >= st.cfg.get("server", "max_connections", 2000):
        await ws.accept()
        await ws.close(code=4029)
        return
    await ws.accept()
    conn = Conn(ws, sess.role)
    conn.start()
    pr = room.presence[sess.role]
    # одно активное соединение на роль: прежнее закрывается
    for old in list(pr.connections):
        old.close(4010, "replaced")
    pr.connections = {conn}
    came_back = st.rooms.touch(room, sess.role)
    try:
        cursor = int(ws.query_params.get("cursor", "0"))
        client_epoch = int(ws.query_params.get("epoch", "-1"))
    except ValueError:
        cursor, client_epoch = 0, -1
    if client_epoch != room.epoch:
        cursor = 0
    conn.send({"v": 1, "type": "hello", "room_id": room.room_id, "epoch": room.epoch,
               "payload": {"state": room.state_for(sess), "server_ts": time.time() * 1000,
                           "speech": st.speech.status()}})
    for ev in room.log.since(cursor):
        conn.send(ev)
    other = PATIENT if sess.role == DOCTOR else DOCTOR
    st.broadcast(room, "participant.state", {"role": sess.role, "present": True, "online": True,
                                             "reconnected": came_back}, roles=(other,), durable=False)
    if room.patient is not None and room.presence[other].online:
        # оба на месте: врач инициирует соединение
        st.broadcast(room, "pair.ready", {"epoch": room.epoch}, roles=(DOCTOR,), durable=False)
    st.metrics.inc("ws_events_connected")
    max_bytes = st.cfg.get("server", "max_ws_message_bytes", 65536)
    try:
        while True:
            raw = await ws.receive_text()
            if not room.is_member(sess):
                break
            st.rooms.touch(room, sess.role)
            if len(raw) > max_bytes:
                conn.send(_error_event(room, None, 413, "too_large", "Слишком большое сообщение"))
                continue
            try:
                msg = json.loads(raw)
                if not isinstance(msg, dict) or not isinstance(msg.get("type"), str):
                    raise ValueError
            except ValueError:
                conn.send(_error_event(room, None, 400, "bad_message", "Некорректное сообщение"))
                continue
            try:
                handle_client_event(st, room, sess, conn, msg)
            except RoomError as e:
                conn.send(_error_event(room, msg.get("request_id"), e.status, e.code, e.message))
            except RequestConflict:
                conn.send(_error_event(room, msg.get("request_id"), 409, "request_conflict",
                                       "Повтор запроса с другим содержимым"))
    except WebSocketDisconnect:
        pass
    except Exception:  # pragma: no cover
        log.exception("events ws failed")
    finally:
        pr.connections.discard(conn)
        conn.close()


def _error_event(room: Room, request_id, status: int, code: str, message: str) -> dict:
    return {"v": 1, "type": "error", "room_id": room.room_id, "epoch": room.epoch,
            "payload": {"request_id": request_id, "status": status, "code": code, "message": message}}


def _ack(conn: Conn, room: Room, request_id, result: dict) -> None:
    conn.send({"v": 1, "type": "ack", "room_id": room.room_id, "epoch": room.epoch,
               "payload": {"request_id": request_id, "result": result}})


DOCTOR_ONLY = {"transcript.start", "transcript.stop", "face.request", "face.recalibrate"}
PATIENT_ONLY = {"consent.grant", "consent.revoke", "face.update", "face.state"}
RELAY = {"rtc.offer", "rtc.answer", "rtc.ice", "rtc.restart", "media.state", "face.recalibrate"}


def handle_client_event(st: AppState, room: Room, sess: Session, conn: Conn, msg: dict) -> None:
    t = msg["type"]
    payload = msg.get("payload") or {}
    if not isinstance(payload, dict):
        raise RoomError(400, "bad_payload", "Некорректные данные события")
    role = sess.role
    other = PATIENT if role == DOCTOR else DOCTOR
    if t == "ping":
        conn.send({"v": 1, "type": "pong", "room_id": room.room_id, "epoch": room.epoch,
                   "payload": {"client_ts": payload.get("client_ts"), "server_ts": time.time() * 1000}})
        return
    if t in DOCTOR_ONLY and role != DOCTOR:
        st.metrics.inc("policy_denied")
        raise RoomError(403, "forbidden", "Команда доступна только врачу")
    if t in PATIENT_ONLY and role != PATIENT:
        st.metrics.inc("policy_denied")
        raise RoomError(403, "forbidden", "Команда доступна только пациенту")
    if t.startswith("transcript.segment"):
        raise RoomError(403, "forbidden", "Создавать реплики может только сервис")

    if t in RELAY:
        if room.patient is None:
            return
        if t.startswith("rtc.") and not isinstance(payload.get("attempt"), (int, str)):
            raise RoomError(400, "bad_attempt", "Нет идентификатора попытки соединения")
        st.broadcast(room, t, payload, roles=(other,), durable=False)
        return

    if t == "face.update":
        if not room.consent.get("face"):
            return  # без согласия пациента результаты не передаются
        now = time.monotonic()
        hz = st.cfg.get("face", "max_update_hz", 12)
        if now - conn.face_last < (1.0 / hz) * 0.9:
            st.metrics.inc("face_rate_limited")
            return
        conn.face_last = now
        st.broadcast(room, "face.update", _face_payload(payload), roles=(DOCTOR,), durable=False)
        st.metrics.inc("face_updates")
        return
    if t == "face.state":
        status = str(payload.get("status", ""))[:40]
        st.broadcast(room, "face.state", {"status": status, "active": bool(payload.get("active"))},
                     roles=(DOCTOR,), durable=False)
        return

    # --- команды с идемпотентностью
    request_id = msg.get("request_id")
    if not isinstance(request_id, str) or not 1 <= len(request_id) <= 80:
        raise RoomError(400, "no_request_id", "Нужен request_id")
    actor = f"{role}:{sess.sid[:8]}"
    prev = room.log.check_request(actor, request_id, {"t": t, "p": payload})
    if prev is not None:
        _ack(conn, room, request_id, prev)
        return
    result = _command(st, room, sess, t, payload)
    room.log.remember_request(actor, request_id, {"t": t, "p": payload}, result)
    _ack(conn, room, request_id, result)


def _face_payload(p: dict) -> dict:
    """Пропустить только разрешённые поля (F6): состояние, время, последовательность,
    рамку, выбранные точки и агрегаты."""
    out: dict[str, Any] = {}

    def num(x, lo=-1e9, hi=1e9):
        return isinstance(x, (int, float)) and not isinstance(x, bool) and lo <= x <= hi

    out["status"] = str(p.get("status", ""))[:32]
    if num(p.get("seq"), 0):
        out["seq"] = int(p["seq"])
    if num(p.get("ts"), 0):
        out["ts"] = float(p["ts"])
    box = p.get("box")
    if isinstance(box, list) and len(box) == 4 and all(num(v, -0.5, 1.5) for v in box):
        out["box"] = [round(float(v), 4) for v in box]
    pts = p.get("points")
    if isinstance(pts, list) and len(pts) <= 64:
        out["points"] = [[round(float(a), 4), round(float(b), 4)] for a, b in
                         (q for q in pts if isinstance(q, list) and len(q) == 2 and num(q[0], -0.5, 1.5)
                          and num(q[1], -0.5, 1.5))]
    ang = p.get("angles")
    if isinstance(ang, dict):
        out["angles"] = {k: round(float(ang[k]), 1) for k in ("yaw", "pitch", "roll") if num(ang.get(k), -360, 360)}
    for k in ("faces", "nods", "shakes"):
        if num(p.get(k), 0, 1e6):
            out[k] = int(p[k])
    for k in ("direction", "last_motion", "calibration"):
        if isinstance(p.get(k), str):
            out[k] = p[k][:24]
    if num(p.get("calib_progress"), 0, 1):
        out["calib_progress"] = float(p["calib_progress"])
    return out


def _command(st: AppState, room: Room, sess: Session, t: str, p: dict) -> dict:
    role = sess.role
    if t == "chat.send":
        _need_pair(room)
        text = room.chat.validate_text(p.get("text"))
        room.chat.count_message()
        ev = st.broadcast(room, "chat.message", {"message_id": f"msg-{room.log.seq + 1}", "kind": "text",
                                                 "author": role, "ts": time.time() * 1000, "text": text})
        st.metrics.inc("chat_messages")
        return {"event_id": ev["event_id"], "message_id": ev["payload"]["message_id"]}

    if t == "transcript.start":
        _need_pair(room)
        room.consent["transcript"] = False
        room.transcript = {"status": "awaiting_consent", "run_id": None, "requested": True}
        st.speech.stop_run(room.room_id, "restart")
        sp = st.speech.status()
        st.broadcast(room, "transcript.state", {"status": "awaiting_consent", "run_id": None,
                                                "speech": sp})
        return {"status": "awaiting_consent"}

    if t == "transcript.stop":
        st.speech.stop_run(room.room_id, "stop")
        room.consent["transcript"] = False
        room.transcript = {"status": "off", "run_id": None, "requested": False}
        st.broadcast(room, "transcript.state", {"status": "off", "run_id": None, "by": "doctor"})
        return {"status": "off"}

    if t == "face.request":
        _need_pair(room)
        room.face_requested = bool(p.get("on", True))
        st.broadcast(room, "face.state", {"requested": room.face_requested, "consent": room.consent["face"]})
        return {"requested": room.face_requested}

    if t in ("consent.grant", "consent.revoke"):
        feature = p.get("feature")
        if feature not in ("transcript", "face"):
            raise RoomError(400, "bad_feature", "Неизвестная функция")
        grant = t == "consent.grant"
        if feature == "transcript":
            if grant:
                if not room.transcript.get("requested"):
                    raise RoomError(409, "not_requested", "Врач не запрашивал транскрибацию")
                room.consent["transcript"] = True
                sp = st.speech.status()
                if not sp["ready"]:
                    room.transcript = {"status": "unavailable", "run_id": None, "requested": True}
                    st.broadcast(room, "transcript.state", {"status": "unavailable", "run_id": None,
                                                            "reason": sp["reason"], "speech": sp})
                    return {"status": "unavailable"}
                run_id = st.speech.start_run(room.room_id, room.epoch, room.pair_started_wall_ms or time.time() * 1000)
                room.transcript = {"status": "active", "run_id": run_id, "requested": True}
                st.broadcast(room, "transcript.state", {"status": "active", "run_id": run_id, "speech": sp,
                                                        "synthetic": sp.get("synthetic", False)})
                return {"status": "active", "run_id": run_id}
            st.speech.stop_run(room.room_id, "revoke")
            room.consent["transcript"] = False
            room.transcript = {"status": "off", "run_id": None, "requested": False}
            st.broadcast(room, "transcript.state", {"status": "off", "run_id": None, "by": "patient"})
            return {"status": "off"}
        room.consent["face"] = grant
        st.broadcast(room, "face.state", {"requested": room.face_requested, "consent": grant})
        return {"consent": grant}

    raise RoomError(400, "unknown_type", "Неизвестный тип события")


# =====================================================================
# WebSocket аудио

async def audio_ws(ws: WebSocket):
    st: AppState = ws.app.state.svyaz
    sess = st.rooms.session(ws.cookies.get(COOKIE))
    try:
        room = st.rooms.require_member(ws.path_params["id"], sess)
    except RoomError:
        await ws.accept()
        await ws.close(code=4003)
        return
    await ws.accept()
    run = st.speech.current_run(room.room_id)
    if run is None or room.transcript.get("status") != "active" or not room.consent.get("transcript"):
        await ws.close(code=4009)  # до подтверждения и после отзыва звук не принимается
        return
    stream_id = None
    try:
        bind = json.loads(await asyncio.wait_for(ws.receive_text(), timeout=10))
        if bind.get("type") != "bind" or bind.get("run_id") != run.run_id:
            await ws.close(code=4009)
            return
        offset = float(bind.get("clock_offset_ms", 0.0))
        if abs(offset) > 24 * 3600 * 1000:
            offset = 0.0
        # роль берётся из сессии сервера, а не из сообщения клиента
        stream_id = st.speech.open_track(room.room_id, room.epoch, run.run_id, sess.role, offset)
        await ws.send_text(json.dumps({"type": "bound", "stream_id": stream_id}))
        st.metrics.inc("audio_streams_opened")
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            data = msg.get("bytes")
            if data is None:
                continue
            if not room.is_member(sess) or room.transcript.get("run_id") != run.run_id:
                await ws.close(code=4009)
                break
            try:
                await st.speech.feed(stream_id, data)
            except PermissionError:
                await ws.close(code=4009)
                break
            except ValueError:
                continue
    except (WebSocketDisconnect, asyncio.TimeoutError, json.JSONDecodeError, PermissionError, TypeError, ValueError):
        pass
    finally:
        if stream_id:
            st.speech.close_track(stream_id, flush=True)


# =====================================================================

def create_app(cfg: Config, *, asr=None, anonymizer=None, tls: bool = False) -> Starlette:
    state = AppState(cfg, asr=asr, anonymizer=anonymizer, tls=tls)
    routes = [
        Route("/", index),
        Route("/join", index),
        Route("/doctor", index),
        Route("/health", health),
        Route("/metrics", metrics),
        Route("/api/v1/config", client_config),
        Route("/api/v1/doctor/session", doctor_session, methods=["POST"]),
        Route("/api/v1/test/doctor-secret", test_doctor_session, methods=["POST"]),
        Route("/api/v1/session", get_session),
        Route("/api/v1/rooms", create_room, methods=["POST"]),
        Route("/api/v1/join", join, methods=["POST"]),
        Route("/api/v1/rooms/{id}/state", room_state),
        Route("/api/v1/rooms/{id}/leave", leave, methods=["POST"]),
        Route("/api/v1/rooms/{id}/images", reserve_image, methods=["POST"]),
        Route("/api/v1/rooms/{id}/images/{file_id}", put_image, methods=["PUT"]),
        Route("/api/v1/rooms/{id}/images/{file_id}", get_image, methods=["GET"]),
        Route("/api/v1/rooms/{id}/images/{file_id}", cancel_image, methods=["DELETE"]),
        WebSocketRoute("/api/v1/rooms/{id}/events", events_ws),
        WebSocketRoute("/api/v1/rooms/{id}/audio", audio_ws),
    ]
    if WEB_DIST.exists():
        routes.append(Mount("/assets", app=StaticFiles(directory=WEB_DIST / "assets"), name="assets"))
    if WEB_VENDOR.exists():
        routes.append(Mount("/vendor", app=StaticFiles(directory=WEB_VENDOR), name="vendor"))
    if MODELS.exists():
        routes.append(Mount("/models", app=StaticFiles(directory=MODELS), name="models"))

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        await state.startup()
        try:
            yield
        finally:
            await state.shutdown()

    try:
        app = Starlette(routes=routes, lifespan=lifespan, max_body_size=2 << 20)
    except TypeError:  # старые версии Starlette без ограничения тела запроса
        app = Starlette(routes=routes, lifespan=lifespan)
    app.state.svyaz = state
    return SecurityApp(app, state)


class SecurityApp:
    """Обёртка ASGI: middleware безопасности поверх Starlette с доступом к state."""

    def __init__(self, app: Starlette, state: AppState):
        self.inner = app
        self.state = state
        self.app = SecurityMiddleware(app, state)

    async def __call__(self, scope, receive, send):
        await self.app(scope, receive, send)
