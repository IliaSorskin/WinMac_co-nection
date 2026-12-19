"""Лёгкий асинхронный клиент HTTP/1.1 и WebSocket без внешних зависимостей.

Используется автотестами и генератором серии A (комнаты и чат без мультимедиа).
Держит cookie отдельно для каждого участника, как независимый профиль браузера."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import ssl
import struct
import time
import uuid
from urllib.parse import urlsplit


class HttpError(Exception):
    def __init__(self, status: int, body: dict | str):
        super().__init__(f"HTTP {status}: {body}")
        self.status = status
        self.body = body


class Client:
    def __init__(self, base_url: str, *, cafile: str | None = None, origin: str | None = None):
        u = urlsplit(base_url)
        self.scheme = u.scheme
        self.host = u.hostname
        self.port = u.port or (443 if u.scheme == "https" else 80)
        self.base = base_url.rstrip("/")
        self.origin = origin or self.base
        self.cookies: dict[str, str] = {}
        self.csrf = ""
        self.ssl = None
        if self.scheme == "https":
            self.ssl = ssl.create_default_context(cafile=cafile)

    async def _open(self):
        return await asyncio.open_connection(self.host, self.port, ssl=self.ssl,
                                             server_hostname=self.host if self.ssl else None)

    def _cookie_header(self) -> str:
        return "; ".join(f"{k}={v}" for k, v in self.cookies.items())

    def _take_cookies(self, headers: list[tuple[str, str]]) -> None:
        for k, v in headers:
            if k == "set-cookie":
                pair = v.split(";", 1)[0]
                name, _, val = pair.partition("=")
                if 'max-age=0' in v.lower() or val in ('""', ""):
                    self.cookies.pop(name.strip(), None)
                else:
                    self.cookies[name.strip()] = val.strip()

    async def request(self, method: str, path: str, *, json_body=None, body: bytes | None = None,
                      headers: dict | None = None, raise_for_status: bool = True):
        r, w = await self._open()
        hs = {"Host": f"{self.host}:{self.port}", "Connection": "close", "Origin": self.origin}
        if self.cookies:
            hs["Cookie"] = self._cookie_header()
        if self.csrf:
            hs["X-CSRF-Token"] = self.csrf
        if json_body is not None:
            body = json.dumps(json_body).encode()
            hs["Content-Type"] = "application/json"
        if body is not None:
            hs["Content-Length"] = str(len(body))
        hs.update(headers or {})
        req = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hs.items()) + "\r\n"
        w.write(req.encode() + (body or b""))
        await w.drain()
        status_line = await r.readline()
        status = int(status_line.split()[1])
        rh: list[tuple[str, str]] = []
        while True:
            line = await r.readline()
            if line in (b"\r\n", b""):
                break
            k, _, v = line.decode("latin-1").partition(":")
            rh.append((k.strip().lower(), v.strip()))
        hd = dict(rh)
        if "content-length" in hd:
            data = await r.readexactly(int(hd["content-length"]))
        elif hd.get("transfer-encoding") == "chunked":
            data = b""
            while True:
                size = int((await r.readline()).strip(), 16)
                if size == 0:
                    await r.readline()
                    break
                data += await r.readexactly(size)
                await r.readline()
        else:
            data = await r.read()
        w.close()
        self._take_cookies(rh)
        ctype = hd.get("content-type", "")
        parsed = json.loads(data) if ctype.startswith("application/json") and data else data
        if raise_for_status and status >= 400:
            raise HttpError(status, parsed)
        return status, hd, parsed

    async def ws(self, path: str) -> "WS":
        r, w = await self._open()
        key = base64.b64encode(os.urandom(16)).decode()
        hs = {"Host": f"{self.host}:{self.port}", "Upgrade": "websocket", "Connection": "Upgrade",
              "Sec-WebSocket-Key": key, "Sec-WebSocket-Version": "13", "Origin": self.origin}
        if self.cookies:
            hs["Cookie"] = self._cookie_header()
        req = f"GET {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hs.items()) + "\r\n"
        w.write(req.encode())
        await w.drain()
        status_line = await r.readline()
        while True:
            line = await r.readline()
            if line in (b"\r\n", b""):
                break
        code = int(status_line.split()[1])
        if code != 101:
            w.close()
            raise HttpError(code, "websocket rejected")
        return WS(r, w)

    # --- удобные обёртки протокола «Связь»
    async def doctor_login(self, secret: str) -> None:
        _, _, d = await self.request("POST", "/api/v1/doctor/session", json_body={"secret": secret})
        self.csrf = d["csrf"]

    async def create_room(self) -> dict:
        _, _, d = await self.request("POST", "/api/v1/rooms", json_body={})
        return d

    async def join(self, code: str) -> dict:
        _, _, d = await self.request("POST", "/api/v1/join", json_body={"code": code})
        self.csrf = d["csrf"]
        return d


class WS:
    def __init__(self, r, w):
        self.r, self.w = r, w
        self.closed = False
        self.close_code: int | None = None

    def _frame(self, op: int, payload: bytes) -> bytes:
        mask = os.urandom(4)
        n = len(payload)
        if n < 126:
            hdr = struct.pack(">BB", 0x80 | op, 0x80 | n)
        elif n < 65536:
            hdr = struct.pack(">BBH", 0x80 | op, 0x80 | 126, n)
        else:
            hdr = struct.pack(">BBQ", 0x80 | op, 0x80 | 127, n)
        return hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))

    async def send_text(self, s: str) -> None:
        self.w.write(self._frame(0x1, s.encode()))
        await self.w.drain()

    async def send_json(self, obj) -> None:
        await self.send_text(json.dumps(obj, ensure_ascii=False))

    async def send_bytes(self, b: bytes) -> None:
        self.w.write(self._frame(0x2, b))
        await self.w.drain()

    async def recv(self, timeout: float | None = None):
        while True:
            hdr = await asyncio.wait_for(self.r.readexactly(2), timeout)
            op = hdr[0] & 0x0F
            n = hdr[1] & 0x7F
            if n == 126:
                n = struct.unpack(">H", await self.r.readexactly(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", await self.r.readexactly(8))[0]
            data = await self.r.readexactly(n) if n else b""
            if op == 0x8:
                self.closed = True
                self.close_code = struct.unpack(">H", data[:2])[0] if len(data) >= 2 else 1005
                return None
            if op == 0x9:
                self.w.write(self._frame(0xA, data))
                continue
            if op == 0xA:
                continue
            return data.decode() if op == 0x1 else data

    async def recv_json(self, timeout: float | None = 5.0):
        m = await self.recv(timeout)
        return None if m is None else json.loads(m)

    async def wait_for(self, type_: str, timeout: float = 5.0, pred=None) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise asyncio.TimeoutError(type_)
            m = await self.recv_json(left)
            if m is None:
                raise ConnectionError(f"closed {self.close_code}")
            if m.get("type") == type_ and (pred is None or pred(m)):
                return m

    async def command(self, type_: str, payload: dict | None = None, request_id: str | None = None,
                      timeout: float = 5.0) -> dict:
        rid = request_id or uuid.uuid4().hex
        await self.send_json({"type": type_, "request_id": rid, "payload": payload or {}})
        while True:
            m = await self.recv_json(timeout)
            if m is None:
                raise ConnectionError(f"closed {self.close_code}")
            if m.get("type") in ("ack", "error") and m["payload"].get("request_id") == rid:
                return m

    async def close(self) -> None:
        if not self.closed:
            try:
                self.w.write(self._frame(0x8, struct.pack(">H", 1000)))
                await self.w.drain()
            except Exception:
                pass
        self.w.close()
        self.closed = True
