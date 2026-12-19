"""Переписка и изображения с возобновляемой загрузкой (раздел 4.3)."""
from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass, field

from .config import Config
from .imagecheck import ALLOWED_DECLARED, ImageError, verify_image
from .rooms import RoomError
from .util import new_id

HEX64 = re.compile(r"^[0-9a-f]{64}$")


@dataclass
class Upload:
    file_id: str
    owner: str
    size: int
    mime: str
    sha256: str
    buf: bytearray = field(default_factory=bytearray)
    done: bool = False
    info: dict | None = None
    created: float = field(default_factory=time.monotonic)

    @property
    def offset(self) -> int:
        return len(self.buf)


class ChatState:
    """Данные переписки одного сеанса (epoch). Всё хранится в памяти."""

    def __init__(self, cfg: Config, epoch: int):
        c = cfg["chat"]
        self.epoch = epoch
        self.max_text = c["max_text_bytes"]
        self.max_messages = c["max_messages_per_session"]
        self.max_images = c["max_images_per_session"]
        self.max_image = c["max_image_bytes"]
        self.max_total = c["max_session_image_bytes"]
        self.max_pixels = c["max_image_pixels"]
        self.max_chunk = c["upload_chunk_bytes"] * 4
        self.messages = 0
        self.uploads: dict[str, Upload] = {}

    # ---- текст
    def validate_text(self, text) -> str:
        if not isinstance(text, str):
            raise RoomError(400, "bad_text", "Сообщение должно быть текстом")
        if not text.strip():
            raise RoomError(400, "empty_text", "Пустое сообщение не отправлено")
        if len(text.encode("utf-8")) > self.max_text:
            raise RoomError(413, "text_too_long", f"Сообщение длиннее {self.max_text} байт")
        if self.messages >= self.max_messages:
            raise RoomError(409, "messages_limit", "Достигнут предел сообщений в сеансе")
        return text

    def count_message(self) -> None:
        self.messages += 1

    # ---- изображения
    def _reserved_bytes(self) -> int:
        return sum(u.size for u in self.uploads.values())

    def reserve(self, owner: str, size, mime, sha256) -> Upload:
        if not isinstance(size, int) or size < 1:
            raise RoomError(400, "bad_size", "Размер файла должен быть не меньше 1 байта")
        if size > self.max_image:
            raise RoomError(413, "image_too_large", "Изображение больше 5 МиБ")
        if not isinstance(mime, str) or mime.lower() not in ALLOWED_DECLARED:
            raise RoomError(400, "bad_type", "Формат не поддерживается: нужны JPG, PNG, GIF, WebP, BMP, HEIC/HEIF")
        if not isinstance(sha256, str) or not HEX64.match(sha256.lower()):
            raise RoomError(400, "bad_hash", "Некорректная контрольная сумма SHA-256")
        if self.messages >= self.max_messages:
            raise RoomError(409, "messages_limit", "Достигнут предел сообщений в сеансе")
        if len(self.uploads) >= self.max_images:
            raise RoomError(409, "images_limit", "В сеансе уже 20 изображений")
        if self._reserved_bytes() + size > self.max_total:
            raise RoomError(413, "session_bytes_limit", "Превышен суммарный объём вложений сеанса (20 МиБ)")
        up = Upload(file_id=new_id("file"), owner=owner, size=size, mime=mime.lower(), sha256=sha256.lower())
        self.uploads[up.file_id] = up
        return up

    def get(self, file_id: str) -> Upload:
        up = self.uploads.get(file_id)
        if up is None:
            raise RoomError(404, "unknown_file", "Файл не найден")
        return up

    def put_chunk(self, owner: str, file_id: str, offset: int, data: bytes) -> Upload:
        up = self.get(file_id)
        if up.owner != owner:
            raise RoomError(403, "forbidden", "Загрузку продолжает только её владелец")
        if up.done:
            return up  # повтор последней части — прежнее подтверждение
        if offset != up.offset:
            raise RoomError(409, "bad_offset", f"Ожидается смещение {up.offset}")
        if len(data) > self.max_chunk:
            raise RoomError(413, "chunk_too_large", "Слишком большая часть файла")
        if up.offset + len(data) > up.size:
            raise RoomError(413, "too_much_data", "Данных больше заявленного размера")
        up.buf.extend(data)
        if up.offset == up.size:
            digest = hashlib.sha256(up.buf).hexdigest()
            if digest != up.sha256:
                self.uploads.pop(file_id, None)
                raise RoomError(400, "hash_mismatch", "Контрольная сумма не совпала, загрузка отменена")
            try:
                up.info = verify_image(bytes(up.buf), up.mime, self.max_pixels)
            except ImageError as e:
                self.uploads.pop(file_id, None)
                raise RoomError(400, "bad_image", str(e)) from e
            up.done = True
            self.messages += 1
        return up

    def cancel(self, owner: str, file_id: str) -> None:
        up = self.get(file_id)
        if up.owner != owner:
            raise RoomError(403, "forbidden", "Отменить загрузку может только её владелец")
        if not up.done:
            self.uploads.pop(file_id, None)

    def clear(self) -> None:
        self.uploads.clear()
        self.messages = 0
