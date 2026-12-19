"""Модульные проверки: комнаты, чат, изображения, аудиопакеты, сегментация, очередь, очистка."""
import asyncio
import hashlib
import math
import struct
import unittest
import zlib

import helpers  # noqa: F401
from svyaz.chat import ChatState
from svyaz.config import load_config
from svyaz.eventlog import EventLog, RequestConflict
from svyaz.imagecheck import ImageError, verify_image
from svyaz.rooms import DOCTOR, RoomError, RoomManager
from svyaz.speech import packets
from svyaz.speech.anonymizer import (AnonymizerError, LabelBook, apply_spans, merge_spans, rule_spans,
                                     validate_response)
from svyaz.speech.scheduler import FairQueue
from svyaz.speech.tracks import Fragment, TrackBuffer
from svyaz.util import RedactingFilter, normalize_code


def png(w, h):
    raw = b"".join(b"\x00" + b"\x10\x20\x30" * w for _ in range(h))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class Rooms(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config(env={})
        self.m = RoomManager(self.cfg)
        self.doc = self.m.redeem_doctor_secret(self.m.issue_doctor_secret())

    def test_code_normalization(self):
        self.assertEqual(normalize_code("  ab12cf "), "AB12CF")
        self.assertIsNone(normalize_code("AB12CG"))
        self.assertIsNone(normalize_code("AB12C"))

    def test_role_selection_gives_no_rights(self):
        with self.assertRaises(RoomError):
            self.m.redeem_doctor_secret("guess")

    def test_secret_single_use(self):
        s = self.m.issue_doctor_secret()
        self.m.redeem_doctor_secret(s)
        with self.assertRaises(RoomError):
            self.m.redeem_doctor_secret(s)

    def test_exactly_one_patient(self):
        room = self.m.create_room(self.doc)
        self.m.join(room.code, "1.1.1.1")
        with self.assertRaises(RoomError) as e:
            self.m.join(room.code, "1.1.1.2")
        self.assertEqual(e.exception.status, 409)

    def test_join_rate_limit(self):
        for _ in range(5):
            with self.assertRaises(RoomError):
                self.m.join("000000", "9.9.9.9")
        with self.assertRaises(RoomError) as e:
            self.m.join("000000", "9.9.9.9")
        self.assertEqual(e.exception.status, 429)

    def test_epoch_changes_and_old_patient_invalid(self):
        room = self.m.create_room(self.doc)
        _, p1 = self.m.join(room.code, "1")
        e1 = room.epoch
        self.m.leave(p1)
        self.assertFalse(room.is_member(p1))
        _, p2 = self.m.join(room.code, "1")
        self.assertGreater(room.epoch, e1)
        self.assertTrue(room.is_member(p2))
        self.assertFalse(p1.valid)

    def test_close_room_invalidates_patient_keeps_doctor_login(self):
        room = self.m.create_room(self.doc)
        _, p = self.m.join(room.code, "1")
        self.m.leave(self.doc)
        self.assertFalse(p.valid)
        self.assertIsNone(self.doc.room_id)
        self.assertNotIn(room.code, self.m.codes)

    def test_expiry_and_warning(self):
        room = self.m.create_room(self.doc)
        acts = self.m.sweep(now=room.expires - 299)
        self.assertIn("warn", [a[0] for a in acts])
        acts = self.m.sweep(now=room.expires + 1)
        self.assertIn(("closed", room, "expired"), acts)

    def test_offline_and_reserve(self):
        room = self.m.create_room(self.doc)
        _, p = self.m.join(room.code, "1")
        self.m.touch(room, "patient")
        t = room.presence["patient"].last_seen
        self.assertIn("offline", [a[0] for a in self.m.sweep(now=t + 16)])
        acts = self.m.sweep(now=t + 16 + 31)
        self.assertIn("patient_dropped", [a[0] for a in acts])
        self.assertIsNone(room.patient)

    def test_room_limit(self):
        self.cfg.set("rooms", "max_rooms", 1)
        self.m.create_room(self.doc)
        d2 = self.m.redeem_doctor_secret(self.m.issue_doctor_secret())
        with self.assertRaises(RoomError) as e:
            self.m.create_room(d2)
        self.assertEqual(e.exception.status, 503)


class Certs(unittest.TestCase):
    def test_long_hostname_fits_common_name(self):
        import socket
        import tempfile
        from pathlib import Path
        from unittest import mock
        from svyaz import certs
        with mock.patch.object(socket, "gethostname", return_value="Very-Long-MacBook-Pro-Of-Someone-With-A-Long-Name-12345.local"):
            self.assertLessEqual(len(certs.ca_common_name()), 64)
            with tempfile.TemporaryDirectory() as d:
                certs.ensure_server_cert(Path(d), ["127.0.0.1"], ["localhost"])
                self.assertTrue((Path(d) / "ca.crt").exists())


class Events(unittest.TestCase):
    def test_cursor_and_idempotency(self):
        log = EventLog("r", 1)
        a = log.make("chat.message", {"x": 1})
        log.make("rtc.ice", {})  # эфемерное
        b = log.make("chat.message", {"x": 2})
        self.assertEqual([e["event_id"] for e in log.since(0)], [1, 2])
        self.assertEqual(log.since(a["event_id"]), [b])
        log.remember_request("p", "r1", {"t": 1}, {"ok": 1})
        self.assertEqual(log.check_request("p", "r1", {"t": 1}), {"ok": 1})
        with self.assertRaises(RequestConflict):
            log.check_request("p", "r1", {"t": 2})


class Chat(unittest.TestCase):
    def setUp(self):
        self.c = ChatState(load_config(env={}), 1)

    def test_text_limits(self):
        self.c.validate_text("а" * 2000)  # 4000 байт
        with self.assertRaises(RoomError):
            self.c.validate_text("а" * 2000 + "b")  # 4001 байт
        with self.assertRaises(RoomError):
            self.c.validate_text("   ")

    def test_upload_resume_and_hash(self):
        data = png(64, 64)
        up = self.c.reserve("doctor", len(data), "image/png", hashlib.sha256(data).hexdigest())
        self.c.put_chunk("doctor", up.file_id, 0, data[:100])
        with self.assertRaises(RoomError) as e:
            self.c.put_chunk("doctor", up.file_id, 0, data[:100])
        self.assertEqual(e.exception.status, 409)
        with self.assertRaises(RoomError):
            self.c.put_chunk("patient", up.file_id, 100, data[100:])
        up = self.c.put_chunk("doctor", up.file_id, 100, data[100:])
        self.assertTrue(up.done)
        self.assertEqual(up.info["width"], 64)

    def test_hash_mismatch(self):
        data = png(8, 8)
        up = self.c.reserve("doctor", len(data), "image/png", "0" * 64)
        with self.assertRaises(RoomError):
            self.c.put_chunk("doctor", up.file_id, 0, data)

    def test_size_limits(self):
        self.c.reserve("doctor", 5 * 1024 * 1024, "image/png", "a" * 64)
        with self.assertRaises(RoomError) as e:
            self.c.reserve("doctor", 5 * 1024 * 1024 + 1, "image/png", "a" * 64)
        self.assertEqual(e.exception.status, 413)
        with self.assertRaises(RoomError):
            self.c.reserve("doctor", 0, "image/png", "a" * 64)

    def test_session_quota(self):
        for _ in range(4):
            self.c.reserve("doctor", 5 * 1024 * 1024, "image/png", "a" * 64)
        with self.assertRaises(RoomError):
            self.c.reserve("doctor", 1, "image/png", "a" * 64)


class Images(unittest.TestCase):
    def test_png_ok(self):
        info = verify_image(png(10, 20), "image/png", 10**6)
        self.assertEqual((info["width"], info["height"]), (10, 20))

    def test_type_mismatch(self):
        with self.assertRaises(ImageError):
            verify_image(png(10, 10), "image/jpeg", 10**6)

    def test_pixel_bomb(self):
        hdr = png(10, 10)
        bomb = hdr[:16] + struct.pack(">II", 50000, 50000) + hdr[24:]
        with self.assertRaises(ImageError):
            verify_image(bomb, "image/png", 40_000_000)

    def test_not_image(self):
        with self.assertRaises(ImageError):
            verify_image(b"<html>", "image/png", 10**6)


def tone(ms, freq=220.0, amp=0.3):
    n = int(16 * ms)
    return b"".join(struct.pack("<h", int(amp * 32767 * math.sin(2 * math.pi * freq * i / 16000))) for i in range(n))


def silence(ms):
    return bytes(int(16 * ms) * 2)


def feed_all(tb, pcm, seq0=0, t0=1_000_000.0):
    out = []
    for k in range(0, len(pcm), packets.BLOCK_BYTES * 5):
        chunk = pcm[k:k + packets.BLOCK_BYTES * 5]
        if len(chunk) % packets.BLOCK_BYTES:
            break
        seq = seq0 + k // packets.BLOCK_BYTES
        out += tb.feed(packets.decode(packets.encode(seq, t0 + seq * 20, chunk)))
    return out


class Audio(unittest.TestCase):
    def tb(self):
        return TrackBuffer(room_id="r", epoch=1, run_id="run", role="patient", stream_id="s",
                           session_origin_ms=1_000_000.0, clock_offset_ms=0.0)

    def test_packet_roundtrip_and_errors(self):
        pkt = packets.decode(packets.encode(7, 123.0, bytes(3200)))
        self.assertEqual((pkt.first_seq, pkt.nblocks), (7, 5))
        with self.assertRaises(packets.PacketError):
            packets.decode(b"XXXX" + bytes(20))
        with self.assertRaises(packets.PacketError):
            packets.decode(packets.encode(1, 1.0, bytes(640))[:-2])

    def test_segment_after_pause(self):
        out = feed_all(self.tb(), silence(400) + tone(1000) + silence(800))
        self.assertEqual(len(out), 1)
        f = out[0]
        self.assertAlmostEqual(f.start_ms, 200, delta=80)
        self.assertGreater(f.voiced_ms, 800)

    def test_short_yes_kept_silence_dropped(self):
        tb = self.tb()
        self.assertEqual(len(feed_all(tb, silence(400) + tone(200) + silence(800))), 1)
        self.assertEqual(len(feed_all(self.tb(), silence(3000))), 0)

    def test_max_segment_15s(self):
        out = feed_all(self.tb(), tone(16000))
        self.assertGreaterEqual(len(out), 1)
        self.assertLessEqual(out[0].duration_ms, 15000 + 1)

    def test_duplicates_and_small_gap_filled(self):
        tb = self.tb()
        pcm = tone(400)
        feed_all(tb, pcm)
        feed_all(tb, pcm)  # повтор тех же номеров
        self.assertEqual(tb.stats.duplicates, 20)
        tb2 = self.tb()
        feed_all(tb2, tone(200), seq0=0)
        feed_all(tb2, tone(200), seq0=15)  # пропуск 5 блоков = 100 мс
        self.assertEqual(tb2.stats.filled, 5)

    def test_large_gap_finishes_fragment(self):
        tb = self.tb()
        feed_all(tb, silence(200) + tone(600), seq0=0)
        out = feed_all(tb, tone(600) + silence(800), seq0=200)
        self.assertTrue(any(f.truncated for f in out) or tb.stats.gaps == 1)
        self.assertEqual(tb.stats.gaps, 1)
        self.assertTrue(any(f.gap_before for f in out))


def frag(room, ms, role="patient", run="r1", stream="s"):
    return Fragment(room_id=room, epoch=1, run_id=run, role=role, stream_id=stream, index=0, start_ms=0, end_ms=ms,
                    pcm=bytes(int(ms * 32)), voiced_ms=int(ms))


class Queue(unittest.TestCase):
    def test_round_robin_between_rooms(self):
        async def go():
            q = FairQueue(max_track_backlog_ms=60000, max_total_bytes=1 << 30)
            for _ in range(3):
                await q.put(frag("A", 1000))
            await q.put(frag("B", 1000))
            return [(await q.get()).room_id for _ in range(4)]
        self.assertEqual(asyncio.run(go()), ["A", "B", "A", "A"])

    def test_track_backlog_drops_oldest_and_reports(self):
        dropped = []

        async def go():
            q = FairQueue(max_track_backlog_ms=30000, max_total_bytes=1 << 30, on_drop=lambda f, r: dropped.append(r))
            for _ in range(4):
                await q.put(frag("A", 10000))
            return len(q)
        self.assertEqual(asyncio.run(go()), 3)
        self.assertEqual(dropped, ["track_backlog"])

    def test_cancel_run(self):
        async def go():
            q = FairQueue(max_track_backlog_ms=60000, max_total_bytes=1 << 30)
            await q.put(frag("A", 1000, run="old"))
            await q.put(frag("A", 1000, run="new"))
            q.cancel("A", run_id="old")
            return (await q.get()).run_id
        self.assertEqual(asyncio.run(go()), "new")


class Anonymizer(unittest.TestCase):
    TEXT = "Меня зовут Иван Петров, телефон +7 912 345-67-89, принимаю 500 мг три дня, Иван Петров."

    def test_rules_and_model_spans(self):
        book = LabelBook()
        raw = '{"entities":[{"text":"Иван Петров","type":"NAME"},{"text":"500 мг","type":"NAME"},{"text":"Сидоров","type":"NAME"}]}'
        spans = rule_spans(self.TEXT) + validate_response(raw, self.TEXT)
        out = apply_spans(self.TEXT, spans, book)
        self.assertEqual(out.count("[ИМЯ_1]"), 2)
        self.assertIn("[ТЕЛЕФОН_1]", out)
        self.assertIn("500 мг", out)      # дозировка сохранена
        self.assertIn("три дня", out)     # длительность сохранена
        self.assertNotIn("Иван", out)

    def test_stable_labels_within_session(self):
        book = LabelBook()
        a = apply_spans("Анна пришла", [(0, 4, "NAME")], book)
        b = apply_spans("Где Анна?", [(4, 8, "NAME")], book)
        c = apply_spans("Олег", [(0, 4, "NAME")], book)
        self.assertEqual((a[:7], b[4:11], c), ("[ИМЯ_1]", "[ИМЯ_1]", "[ИМЯ_2]"))

    def test_merge_overlaps(self):
        self.assertEqual(merge_spans([(0, 5, "NAME"), (3, 9, "ADDRESS"), (12, 14, "PHONE")]), [(0, 9, "NAME"), (12, 14, "PHONE")])

    def test_bad_schema_raises(self):
        for raw in ("не json", '{"items":[]}', '{"entities":[{"text":1,"type":"NAME"}]}',
                    '{"entities":[{"text":"x","type":"PERSON"}]}'):
            with self.assertRaises(AnonymizerError):
                validate_response(raw, "x")


class Logging(unittest.TestCase):
    def test_redaction(self):
        import logging
        rec = logging.LogRecord("x", 20, "", 0, '"GET /api/v1/rooms/room-abc/images/file-xyz?download=1 HTTP/1.1" 200', (), None)
        RedactingFilter().filter(rec)
        msg = rec.getMessage()
        self.assertNotIn("room-abc", msg)
        self.assertNotIn("file-xyz", msg)
        self.assertNotIn("download", msg)


if __name__ == "__main__":
    unittest.main()
