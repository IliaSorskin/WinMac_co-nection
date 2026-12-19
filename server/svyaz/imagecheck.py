"""Проверка фактического типа и размеров изображения по содержимому (раздел 4.3).

Размеры читаются из заголовков без полного декодирования, чтобы до декодирования
отсечь «бомбы» с огромным числом пикселей. Если установлен Pillow, затем
выполняется контрольное декодирование (кроме HEIC/HEIF без плагина)."""
from __future__ import annotations

import io
import struct

MIME_BY_KIND = {
    "jpeg": "image/jpeg",
    "png": "image/png",
    "gif": "image/gif",
    "webp": "image/webp",
    "bmp": "image/bmp",
    "heic": "image/heic",
}
ALLOWED_DECLARED = {
    "image/jpeg": "jpeg", "image/jpg": "jpeg", "image/png": "png", "image/gif": "gif",
    "image/webp": "webp", "image/bmp": "bmp", "image/x-ms-bmp": "bmp",
    "image/heic": "heic", "image/heif": "heic", "image/heic-sequence": "heic", "image/heif-sequence": "heic",
}
BROWSER_PREVIEW = {"jpeg", "png", "gif", "webp", "bmp"}


class ImageError(Exception):
    pass


def sniff(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:2] == b"BM":
        return "bmp"
    if data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"heim", b"heis"):
        return "heic"
    return None


def _jpeg_size(d: bytes) -> tuple[int, int]:
    i = 2
    while i + 9 < len(d):
        if d[i] != 0xFF:
            i += 1
            continue
        marker = d[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        seglen = struct.unpack(">H", d[i + 2:i + 4])[0]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            h, w = struct.unpack(">HH", d[i + 5:i + 9])
            return w, h
        i += 2 + seglen
    raise ImageError("Не найден заголовок кадра JPEG")


def _webp_size(d: bytes) -> tuple[int, int]:
    chunk = d[12:16]
    if chunk == b"VP8 ":
        w, h = struct.unpack("<HH", d[26:30])
        return w & 0x3FFF, h & 0x3FFF
    if chunk == b"VP8L":
        b = d[21:25]
        w = 1 + (((b[1] & 0x3F) << 8) | b[0])
        h = 1 + (((b[3] & 0xF) << 10) | (b[2] << 2) | ((b[1] & 0xC0) >> 6))
        return w, h
    if chunk == b"VP8X":
        w = 1 + int.from_bytes(d[24:27], "little")
        h = 1 + int.from_bytes(d[27:30], "little")
        return w, h
    raise ImageError("Неизвестный формат WebP")


def _heic_size(d: bytes) -> tuple[int, int]:
    idx = d.find(b"ispe")
    if idx < 4 or idx + 16 > len(d):
        raise ImageError("Не найдены размеры HEIC")
    w, h = struct.unpack(">II", d[idx + 8:idx + 16])
    return w, h


def dimensions(kind: str, d: bytes) -> tuple[int, int]:
    try:
        if kind == "png":
            return struct.unpack(">II", d[16:24])
        if kind == "gif":
            return struct.unpack("<HH", d[6:10])
        if kind == "bmp":
            w, h = struct.unpack("<ii", d[18:26])
            return abs(w), abs(h)
        if kind == "jpeg":
            return _jpeg_size(d)
        if kind == "webp":
            return _webp_size(d)
        if kind == "heic":
            return _heic_size(d)
    except struct.error as e:
        raise ImageError("Повреждённый заголовок изображения") from e
    raise ImageError("Неподдерживаемый формат")


def verify_image(data: bytes, declared_mime: str, max_pixels: int) -> dict:
    kind = sniff(data)
    if kind is None:
        raise ImageError("Файл не является поддерживаемым изображением")
    declared = ALLOWED_DECLARED.get((declared_mime or "").lower())
    if declared is None or declared != kind:
        raise ImageError("Фактический тип файла не совпадает с заявленным")
    w, h = dimensions(kind, data)
    if w <= 0 or h <= 0:
        raise ImageError("Некорректные размеры изображения")
    if w * h > max_pixels:
        raise ImageError("Слишком большое разрешение изображения")
    decoded = False
    if kind != "heic":
        try:
            from PIL import Image  # type: ignore
            Image.MAX_IMAGE_PIXELS = max_pixels
            with Image.open(io.BytesIO(data)) as im:
                im.load()
            decoded = True
        except ImportError:
            decoded = False
        except Exception as e:
            raise ImageError("Изображение не декодируется") from e
    return {"kind": kind, "mime": MIME_BY_KIND[kind], "width": w, "height": h,
            "preview": kind in BROWSER_PREVIEW, "decoded": decoded}
