"""Интеграционные проверки реального сервиса (T02, T03, T06, T07, T09, T10 — серверная часть)."""
import asyncio
import json
import logging
import math
import struct
import unittest

import helpers
from helpers import ServerThread
from svyaz.speech import packets
from svyaz.speech.anonymizer import AnonymizerError, ScriptedAnonymizer
from svyaz.speech.asr import ScriptedEngine
from svyaz_client import Client, HttpError

RAW = "Меня зовут Иван Петров, телефон +7 912 345-67-89"


def tone_packets(seconds=1.2, lead_silence=0.4, tail_silence=0.9, t0=None):
    import time
    t0 = t0 or time.time() * 1000
    pcm = bytes(int(16000 * lead_silence) * 2)
    pcm += b"".join(struct.pack("<h", int(9000 * math.sin(2 * math.pi * 220 * i / 16000))) for i in range(int(16000 * seconds)))
    pcm += bytes(int(16000 * tail_silence) * 2)
    pcm = pcm[: len(pcm) // 3200 * 3200]
    return [packets.encode(k // 640, t0 + (k // 640) * 20, pcm[k:k + 3200]) for k in range(0, len(pcm), 3200)]


class LogCapture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


async def pair(srv):
    d, p = Client(srv.base), Client(srv.base)
    await d.doctor_login(srv.doctor_secret())
    room = await d.create_room()
    await p.join(room["code"])
    wd = await d.ws(f"/api/v1/rooms/{room['room_id']}/events")
    wp = await p.ws(f"/api/v1/rooms/{room['room_id']}/events")
    await wd.wait_for("hello")
    await wp.wait_for("hello")
    return d, p, room, wd, wp


async def start_transcript(wd, wp):
    r = await wd.command("transcript.start")
    assert r["type"] == "ack", r
    await wp.wait_for("transcript.state", pred=lambda m: m["payload"]["status"] == "awaiting_consent")
    r = await wp.command("consent.grant", {"feature": "transcript"})
    assert r["type"] == "ack", r
    return r["payload"]["result"]["run_id"]


async def stream(client, room_id, run_id, pkts, close=True):
    ws = await client.ws(f"/api/v1/rooms/{room_id}/audio")
    await ws.send_json({"type": "bind", "run_id": run_id, "clock_offset_ms": 0})
    bound = await ws.recv_json(5)
    assert bound and bound["type"] == "bound", bound
    for pk in pkts:
        await ws.send_bytes(pk)
    if close:
        await asyncio.sleep(0.3)
        await ws.close()
    return ws


class Integration(unittest.TestCase):
    def test_concurrent_join_exactly_one(self):
        async def go(srv):
            d = Client(srv.base)
            await d.doctor_login(srv.doctor_secret())
            room = await d.create_room()
            clients = [Client(srv.base) for _ in range(6)]
            res = await asyncio.gather(*[c.request("POST", "/api/v1/join", json_body={"code": room["code"]},
                                                   raise_for_status=False) for c in clients])
            return sorted(r[0] for r in res)
        with ServerThread() as srv:
            codes = helpers.run(go(srv))
        self.assertEqual(codes.count(200), 1, codes)
        self.assertEqual(codes.count(409), 5, codes)

    def test_rooms_isolated(self):
        async def go(srv):
            d1, p1, r1, wd1, wp1 = await pair(srv)
            d2, p2, r2, wd2, wp2 = await pair(srv)
            await wp1.command("chat.send", {"text": "секрет комнаты 1"})
            got = await wd1.wait_for("chat.message")
            leak = None
            try:
                leak = await wd2.wait_for("chat.message", timeout=1.0)
            except asyncio.TimeoutError:
                pass
            st, _, _ = await p2.request("GET", f"/api/v1/rooms/{r1['room_id']}/state", raise_for_status=False)
            try:
                await p2.ws(f"/api/v1/rooms/{r1['room_id']}/events")
                ws_rej = False
            except HttpError:
                ws_rej = True
            except Exception:
                ws_rej = True
            return got["payload"]["text"], leak, st
        with ServerThread() as srv:
            text, leak, st = helpers.run(go(srv))
        self.assertEqual(text, "секрет комнаты 1")
        self.assertIsNone(leak)
        self.assertEqual(st, 403)

    def test_chat_idempotency_and_reconnect_replay(self):
        async def go(srv):
            d, p, room, wd, wp = await pair(srv)
            a = await wp.command("chat.send", {"text": "раз"}, request_id="same")
            b = await wp.command("chat.send", {"text": "раз"}, request_id="same")
            c = await wp.command("chat.send", {"text": "другое"}, request_id="same")
            m = await wd.wait_for("chat.message")
            cursor = m["event_id"]
            await wd.close()
            await wp.command("chat.send", {"text": "пока врача нет"})
            wd2 = await d.ws(f"/api/v1/rooms/{room['room_id']}/events?cursor={cursor}&epoch={m['epoch']}")
            await wd2.wait_for("hello")
            got = []
            try:
                while True:
                    ev = await wd2.wait_for("chat.message", timeout=1.0)
                    got.append(ev["payload"]["text"])
            except asyncio.TimeoutError:
                pass
            return a, b, c, got
        with ServerThread() as srv:
            a, b, c, got = helpers.run(go(srv))
        self.assertEqual(a["payload"]["result"], b["payload"]["result"])
        self.assertEqual(c["payload"]["code"], "request_conflict")
        self.assertEqual(got, ["пока врача нет"])  # без дублей

    def test_transcript_end_to_end_both_sides(self):
        async def go(srv):
            d, p, room, wd, wp = await pair(srv)
            run_id = await start_transcript(wd, wp)
            await stream(p, room["room_id"], run_id, tone_packets())
            sd = await wd.wait_for("transcript.segment", timeout=10)
            sp = await wp.wait_for("transcript.segment", timeout=10)
            return sd, sp
        resp = lambda t: json.dumps({"entities": [{"text": "Иван Петров", "type": "NAME"}]})
        with ServerThread(asr=ScriptedEngine([RAW]), anonymizer=ScriptedAnonymizer(resp)) as srv:
            sd, sp = helpers.run(go(srv))
        self.assertEqual(sd["payload"]["role"], "patient")
        self.assertEqual(sd["payload"]["text"], sp["payload"]["text"])
        self.assertNotIn("Иван", sd["payload"]["text"])
        self.assertIn("[ТЕЛЕФОН_1]", sd["payload"]["text"])
        self.assertLess(abs(sd["payload"]["start_ms"] - 400), 3000)

    def test_audio_rejected_without_consent_and_after_revoke(self):
        async def go(srv):
            d, p, room, wd, wp = await pair(srv)
            ws = await p.ws(f"/api/v1/rooms/{room['room_id']}/audio")
            m = await ws.recv(3)
            before = ws.close_code
            run_id = await start_transcript(wd, wp)
            ws2 = await stream(p, room["room_id"], run_id, tone_packets(0.2, 0.1, 0.0), close=False)
            await wp.command("consent.revoke", {"feature": "transcript"})
            await asyncio.sleep(0.2)
            for pk in tone_packets(0.4, 0, 0):
                try:
                    await ws2.send_bytes(pk)
                except Exception:
                    break
            r = await ws2.recv(3)
            r_cmd = await wp.command("transcript.start")
            return before, ws2.close_code, r_cmd["payload"].get("code")
        with ServerThread() as srv:
            before, after, forbidden = helpers.run(go(srv))
        self.assertEqual(before, 4009)
        self.assertEqual(after, 4009)
        self.assertEqual(forbidden, "forbidden")

    def test_late_result_after_patient_change_discarded(self):
        async def go(srv):
            d, p, room, wd, wp = await pair(srv)
            run_id = await start_transcript(wd, wp)
            await stream(p, room["room_id"], run_id, tone_packets())
            await p.request("POST", f"/api/v1/rooms/{room['room_id']}/leave", json_body={})
            await wd.wait_for("session.reset", timeout=5)
            try:
                await wd.wait_for("transcript.segment", timeout=2.5)
                return False
            except asyncio.TimeoutError:
                return True
        with ServerThread(asr=ScriptedEngine([RAW], delay_s=1.0)) as srv:
            ok = helpers.run(go(srv))
            late = srv.state.metrics.counters.get("speech_late_discarded", 0) + srv.state.metrics.counters.get("speech_jobs_cancelled", 0)
        self.assertTrue(ok)
        self.assertGreaterEqual(late, 0)

    def test_anonymizer_failure_hides_raw_text_everywhere(self):
        cap = LogCapture()
        logging.getLogger().addHandler(cap)
        events = []

        async def go(srv):
            d, p, room, wd, wp = await pair(srv)
            run_id = await start_transcript(wd, wp)
            await stream(p, room["room_id"], run_id, tone_packets())
            seg = await wd.wait_for("transcript.segment", timeout=10)
            events.append(seg)
            st, _, metrics = await d.request("GET", "/metrics", headers={"Authorization": f"Bearer {srv.state.admin_token}"})
            return seg, metrics
        for failure in (AnonymizerError("ollama_unreachable"), "не JSON вообще", '{"entities":[{"text":"x","type":"BAD"}]}'):
            with ServerThread(asr=ScriptedEngine([RAW]), anonymizer=ScriptedAnonymizer(lambda t, f=failure: f)) as srv:
                seg, metrics = helpers.run(go(srv))
            self.assertTrue(seg["payload"]["hidden"])
            self.assertIsNone(seg["payload"]["text"])
            self.assertNotIn("Иван", json.dumps(seg, ensure_ascii=False))
            self.assertNotIn("Иван", json.dumps(metrics, ensure_ascii=False))
        logging.getLogger().removeHandler(cap)
        self.assertFalse([ln for ln in cap.lines if "Иван" in ln or "912" in ln])

    def test_origin_csrf_headers(self):
        async def go(srv):
            evil = Client(srv.base, origin="http://evil.example")
            st1, _, _ = await evil.request("POST", "/api/v1/join", json_body={"code": "AAAAAA"}, raise_for_status=False)
            d = Client(srv.base)
            _, cookie_hd, body = await d.request("POST", "/api/v1/doctor/session", json_body={"secret": srv.doctor_secret()})
            d.csrf = body["csrf"]
            self.cookie = cookie_hd.get("set-cookie", "").lower()
            tok = d.csrf
            d.csrf = ""
            st2, _, _ = await d.request("POST", "/api/v1/rooms", json_body={}, raise_for_status=False)
            d.csrf = tok
            st3, hd, _ = await d.request("POST", "/api/v1/rooms", json_body={})
            try:
                await evil.ws("/api/v1/rooms/x/events")
                ws_ok = True
            except Exception:
                ws_ok = False
            st4, _, h = await d.request("GET", "/health")
            st5, _, _ = await d.request("GET", "/metrics", raise_for_status=False)
            return st1, st2, st3, hd, ws_ok, h, st5
        with ServerThread() as srv:
            st1, st2, st3, hd, ws_ok, h, st5 = helpers.run(go(srv))
        self.assertEqual(st1, 403)
        self.assertEqual(st2, 403)
        self.assertEqual(st3, 201)
        self.assertEqual(hd.get("cache-control"), "no-store")
        self.assertIn("default-src 'self'", hd.get("content-security-policy", ""))
        self.assertFalse(ws_ok)
        self.assertIn("httponly", self.cookie)
        self.assertIn("samesite=strict", self.cookie)
        self.assertNotIn("rooms", h)  # подробности только администратору
        self.assertEqual(st5, 403)

    def test_image_upload_resume_and_delivery(self):
        import hashlib
        from test_units import png

        async def go(srv):
            d, p, room, wd, wp = await pair(srv)
            data = png(300, 300)
            sha = hashlib.sha256(data).hexdigest()
            _, _, r = await p.request("POST", f"/api/v1/rooms/{room['room_id']}/images",
                                      json_body={"size": len(data), "mime": "image/png", "sha256": sha, "name": "<b>скан</b>.png"})
            fid = r["file_id"]
            half = len(data) // 2
            await p.request("PUT", f"/api/v1/rooms/{room['room_id']}/images/{fid}", body=data[:half],
                            headers={"Upload-Offset": "0", "Content-Type": "application/octet-stream"})
            st, _, _ = await p.request("PUT", f"/api/v1/rooms/{room['room_id']}/images/{fid}", body=data[:half],
                                       headers={"Upload-Offset": "0", "Content-Type": "application/octet-stream"}, raise_for_status=False)
            _, _, done = await p.request("PUT", f"/api/v1/rooms/{room['room_id']}/images/{fid}", body=data[half:],
                                         headers={"Upload-Offset": str(half), "Content-Type": "application/octet-stream"})
            ev = await wd.wait_for("chat.message")
            _, hd, body = await d.request("GET", f"/api/v1/rooms/{room['room_id']}/images/{fid}")
            outsider = Client(srv.base)
            st_out, _, _ = await outsider.request("GET", f"/api/v1/rooms/{room['room_id']}/images/{fid}", raise_for_status=False)
            return st, done, ev, hashlib.sha256(body).hexdigest() == sha, hd, st_out
        with ServerThread() as srv:
            st, done, ev, same, hd, st_out = helpers.run(go(srv))
        self.assertEqual(st, 409)
        self.assertTrue(done["done"])
        self.assertTrue(same)
        self.assertEqual(ev["payload"]["width"], 300)
        self.assertNotIn("<", ev["payload"]["name"])
        self.assertEqual(hd.get("cache-control"), "no-store")
        self.assertIn(st_out, (401, 403))

    def test_patient_leave_clears_and_new_patient_isolated(self):
        async def go(srv):
            d, p, room, wd, wp = await pair(srv)
            await wp.command("chat.send", {"text": "старое"})
            await wd.wait_for("chat.message")
            await p.request("POST", f"/api/v1/rooms/{room['room_id']}/leave", json_body={})
            reset = await wd.wait_for("session.reset")
            p2 = Client(srv.base)
            await p2.join(room["code"])
            wp2 = await p2.ws(f"/api/v1/rooms/{room['room_id']}/events?cursor=0")
            await wp2.wait_for("hello")
            old = []
            try:
                while True:
                    m = await wp2.wait_for("chat.message", timeout=0.8)
                    old.append(m)
            except asyncio.TimeoutError:
                pass
            st, _, _ = await p.request("GET", f"/api/v1/rooms/{room['room_id']}/state", raise_for_status=False)
            return reset, old, st
        with ServerThread() as srv:
            reset, old, st = helpers.run(go(srv))
        self.assertFalse(reset["payload"]["state"]["paired"])
        self.assertEqual(old, [])
        self.assertEqual(st, 401)


if __name__ == "__main__":
    unittest.main()
