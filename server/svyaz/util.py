"""Общие утилиты: идентификаторы, время, безопасное журналирование."""
from __future__ import annotations

import logging
import re
import secrets
import time

CODE_ALPHABET = "0123456789ABCDEF"
CODE_RE = re.compile(r"^[0-9A-F]{6}$")


def new_secret(nbytes: int = 32) -> str:
    """Случайный секрет; 32 байта = 256 бит (требование ≥128 бит)."""
    return secrets.token_urlsafe(nbytes)


def new_id(prefix: str, nbytes: int = 9) -> str:
    return f"{prefix}-{secrets.token_urlsafe(nbytes)}"


def new_room_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))


def normalize_code(raw: str) -> str | None:
    if not isinstance(raw, str):
        return None
    code = raw.strip().upper()
    return code if CODE_RE.match(code) else None


def now_ms() -> float:
    return time.time() * 1000.0


def mono() -> float:
    return time.monotonic()


class RedactingFilter(logging.Filter):
    """Убирает из журналов пути с параметрами, коды, токены и тела.

    Журналы uvicorn по умолчанию пишут строку запроса; здесь оставляем только
    метод, обобщённый маршрут и статус (раздел 5.2)."""

    _ids = re.compile(r"/(rooms|images)/[^/\s\"?]+")
    _query = re.compile(r"\?[^\s\"]*")

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # pragma: no cover
            return True
        msg = self._query.sub("", msg)
        msg = self._ids.sub(lambda m: f"/{m.group(1)}/:id", msg)
        record.msg = msg
        record.args = ()
        return True


def setup_logging(level: str = "INFO") -> None:
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    flt = RedactingFilter()
    for name in ("", "uvicorn", "uvicorn.access", "uvicorn.error", "svyaz"):
        logging.getLogger(name).addFilter(flt)
    for h in logging.getLogger().handlers:
        h.addFilter(flt)
