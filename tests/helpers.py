"""Запуск реального сервиса в фоновом потоке для интеграционных тестов."""
from __future__ import annotations

import asyncio
import os
import socket
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "server"), str(ROOT / "loadtest")]
_shim = ROOT.parent / "devtools"
if _shim.exists():  # только в песочнице без websockets/wsproto
    try:
        import websockets  # noqa: F401
    except ImportError:
        try:
            import wsproto  # noqa: F401
        except ImportError:
            sys.path.insert(0, str(_shim))

import uvicorn  # noqa: E402

from svyaz.app import create_app  # noqa: E402
from svyaz.config import load_config  # noqa: E402
from svyaz.speech.anonymizer import ScriptedAnonymizer  # noqa: E402
from svyaz.speech.asr import ScriptedEngine  # noqa: E402


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class ServerThread:
    def __init__(self, *, asr=None, anonymizer=None, overrides: dict | None = None):
        self.port = free_port()
        cfg = load_config(env={})
        cfg.set("server", "port", self.port)
        cfg.set("testing", "allow_fake_engines", True)
        cfg.set("testing", "bulk_sessions", True)
        for (sec, key), val in (overrides or {}).items():
            cfg.set(sec, key, val)
        self.cfg = cfg
        self.asr = asr or ScriptedEngine()
        self.anon = anonymizer or ScriptedAnonymizer(lambda t: '{"entities":[]}')
        self.app = create_app(cfg, asr=self.asr, anonymizer=self.anon)
        self.state = self.app.state
        self.svyaz = self.app.state
        self.base = f"http://127.0.0.1:{self.port}"
        conf = uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="warning",
                              ws="auto", lifespan="on")
        self.server = uvicorn.Server(conf)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        for _ in range(200):
            if self.server.started:
                break
            time.sleep(0.02)
        return self

    def __exit__(self, *a):
        self.server.should_exit = True
        self.thread.join(5)

    def doctor_secret(self) -> str:
        return self.state.rooms.issue_doctor_secret()

    def call(self, fn, *args):
        """Выполнить функцию в цикле событий сервера (для доступа к состоянию)."""
        loop = self.server.config.loaded_app  # noqa
        return fn(*args)


def run(coro):
    return asyncio.run(coro)
