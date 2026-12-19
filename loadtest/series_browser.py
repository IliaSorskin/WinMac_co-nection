"""Серии B–E: реальные браузеры Chromium через Playwright (раздел 6.1–6.2).

B — звонок; C — звонок и анализ лица в браузере пациента; D — полная консультация с речью;
E — повтор D на 70 % ёмкости с ухудшением сети (через внешние команды) и обрывом 10 с.

Источники — файлы, переданные Chromium флагами --use-file-for-fake-video-capture и
--use-file-for-fake-audio-capture (см. make_media.py). Обработка не подменяется: браузеры
кодируют и декодируют видео, выполняют MediaPipe, сервис запускает настоящие Whisper и Ollama."""
from __future__ import annotations

import asyncio
import json
import random
import subprocess
import time
from pathlib import Path

from common import ReportDir, StepResult, pct
from svyaz_client import Client

COLLECT_JS = """() => {
  const c = window.__svyazCall; if (!c) return null;
  const st = c.testStats; const r = st.rtc || {};
  const segs = st.segments.splice(0); const fl = st.faceLat.splice(0);
  return { rtc: r, faceRps: c.analyzer.resultsPerSec, faceStatus: c.s.face.status, segs, faceLat: fl,
           pairStarted: st.pairStartedMs, now: c.ch.serverNow(), conn: c.s.rtcState, online: c.s.connOnline,
           ended: !!c.s.ended, transcript: c.s.transcript.status };
}"""


def launch_args(video: str | None, audio: str | None) -> list[str]:
    a = ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required",
         "--disable-background-timer-throttling", "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows",
         "--ignore-certificate-errors-spki-list"]
    if video:
        a.append(f"--use-file-for-fake-video-capture={video}")
    if audio:
        a.append(f"--use-file-for-fake-audio-capture={audio}")
    return a


class BrowserPair:
    def __init__(self, idx, series, base, admin, cafile):
        self.idx, self.series, self.base, self.admin, self.cafile = idx, series, base, admin, cafile
        self.d = self.p = None
        self.ready = False
        self.connect_s = None
        self.media_first_s = None
        self.prev = {"doctor": None, "patient": None}
        self.fps_ok = []           # по секундам, обе стороны
        self.loss = []             # доли потерь за интервал
        self.rtt = []
        self.freeze_max = 0.0
        self.face_ok = []
        self.face_lat = []
        self.tr_lat = []
        self.tr_hidden = 0
        self.tr_text = []
        self.unexpected = 0
        self.errors = 0

    async def start(self, dctx, pctx, report: ReportDir, tags: dict):
        try:
            cli = Client(self.base, cafile=self.cafile)
            _, _, r = await cli.request("POST", "/api/v1/test/doctor-secret", json_body={},
                                        headers={"Authorization": f"Bearer {self.admin}"})
            self.d = await dctx.new_page()
            self.p = await pctx.new_page()
            await self.d.goto(f"{self.base}/doctor#k={r['secret']}")
            await self.d.get_by_role("button", name="Создать комнату").click(timeout=15000)
            await self.d.wait_for_function("() => window.__svyazCall && window.__svyazCall.s.code", timeout=15000)
            code = await self.d.evaluate("() => window.__svyazCall.s.code")
            t0 = time.monotonic()
            await self.p.goto(f"{self.base}/join")
            await self.p.get_by_label("Код комнаты от врача").fill(code)
            await self.p.get_by_role("button", name="Войти").click()
            await self.p.wait_for_function("() => window.__svyazCall && window.__svyazCall.s.connOnline", timeout=15000)
            self.connect_s = time.monotonic() - t0
            for pg in (self.d, self.p):
                await pg.evaluate("async () => { const c = window.__svyazCall; await c.toggleCamera(); await c.toggleMic(); }")
            await self.d.wait_for_function("""async () => { const st = await window.__svyazCall.rtc.stats();
                return st && (st.inbound.video?.framesDecoded||0) > 0 && (st.inbound.audio?.totalSamplesReceived||0) > 0 }""",
                                           timeout=30000, polling=200)
            self.media_first_s = time.monotonic() - t0
            if self.series in ("C", "D", "E"):
                await self.p.evaluate("() => window.__svyazCall.setFaceAnalysis(true)")
            if self.series in ("D", "E"):
                await self.d.evaluate("() => window.__svyazCall.requestTranscript()")
                await self.p.wait_for_function("() => window.__svyazCall.s.consentPrompt", timeout=10000)
                await self.p.evaluate("() => window.__svyazCall.consentTranscript(true)")
                await self.d.wait_for_function("() => window.__svyazCall.s.transcript.status === 'active'", timeout=10000)
            self.ready = True
            report.event(kind="pair_ready", pair=self.idx, connect_s=round(self.connect_s, 3),
                         media_first_s=round(self.media_first_s, 3), **tags)
        except Exception as e:
            self.errors += 1
            report.event(kind="pair_failed", pair=self.idx, reason=type(e).__name__, detail=str(e)[:200], **tags)

    def _delta(self, role, cur):
        prev, self.prev[role] = self.prev[role], cur
        return prev

    async def collect(self, report: ReportDir, tags: dict, measuring: bool):
        if not self.ready:
            return
        for role, page in (("doctor", self.d), ("patient", self.p)):
            try:
                s = await page.evaluate(COLLECT_JS)
            except Exception:
                self.unexpected += 1
                continue
            if not s or s["ended"]:
                self.unexpected += 1
                continue
            prev = self._delta(role, s)
            if not measuring or prev is None:
                continue
            r, pr = s["rtc"] or {}, prev["rtc"] or {}
            vin, pvin = (r.get("inbound") or {}).get("video") or {}, (pr.get("inbound") or {}).get("video") or {}
            dt = max(0.5, ((r.get("at") or 0) - (pr.get("at") or 0)) / 1000) if r.get("at") and pr.get("at") else 1.0
            fps = ((vin.get("framesDecoded") or 0) - (pvin.get("framesDecoded") or 0)) / dt
            self.fps_ok.append(fps >= 12)
            report.sample(**tags, pair=f"{self.idx}:{role}", metric="fps_in", value=round(fps, 2))
            for kind in ("audio", "video"):
                a, b = (r.get("inbound") or {}).get(kind) or {}, (pr.get("inbound") or {}).get(kind) or {}
                rec = (a.get("packetsReceived") or 0) - (b.get("packetsReceived") or 0)
                lost = (a.get("packetsLost") or 0) - (b.get("packetsLost") or 0)
                frac = lost / (rec + lost) if rec + lost > 0 else 0.0
                self.loss.append(frac)
                report.sample(**tags, pair=f"{self.idx}:{role}", metric=f"loss_{kind}", value=round(frac, 4))
            fz = (vin.get("totalFreezesDuration") or 0) - (pvin.get("totalFreezesDuration") or 0)
            self.freeze_max = max(self.freeze_max, fz)
            if r.get("rtt") is not None:
                self.rtt.append(r["rtt"] * 1000)
                report.sample(**tags, pair=f"{self.idx}:{role}", metric="rtt_ms", value=round(r["rtt"] * 1000, 1))
            if role == "patient" and self.series in ("C", "D", "E"):
                rps = s["faceRps"] or 0
                self.face_ok.append(rps >= 6)
                report.sample(**tags, pair=f"{self.idx}:patient", metric="face_rps", value=rps)
            if role == "doctor":
                self.face_lat += s["faceLat"]
            for g in s["segs"]:
                if g.get("hidden"):
                    self.tr_hidden += 1
                lat = (g["recv"] - (s["pairStarted"] + g["end"])) / 1000 if s["pairStarted"] else None
                if lat is not None:
                    self.tr_lat.append(lat)
                    report.sample(**tags, pair=f"{self.idx}:{role}", metric="transcript_s", value=round(lat, 3))
                if role == "doctor" and g.get("text"):
                    self.tr_text.append((g["role"], g["text"]))

    async def close(self):
        for pg in (self.d, self.p):
            try:
                await pg.evaluate("() => window.__svyazCall && window.__svyazCall.leave()")
                await pg.close()
            except Exception:
                pass


def transcript_match(pairs, labels: list | None, cycles: float) -> float | None:
    """Доля ожидаемых размеченных фраз, найденных по роли и контрольным словам."""
    if not labels:
        return None
    expected = found = 0
    for p in pairs:
        for lab in labels:
            n = max(1, int(cycles))
            expected += n
            hits = sum(1 for role, text in p.tr_text if role == lab["role"]
                       and all(k.lower() in text.lower() for k in lab.get("keywords", [])))
            found += min(n, hits)
    return found / expected if expected else None


async def run_step(series: str, base: str, admin: str, n: int, profile: dict, report: ReportDir, *, repeat: int,
                   placement: str, media: dict, cafile: str | None = None, generators: int = 1,
                   stabilize_s: float | None = None, measure_s: float | None = None, labels: list | None = None,
                   impair_cmd: str | None = None, restore_cmd: str | None = None, chromium: str | None = None) -> StepResult:
    from playwright.async_api import async_playwright
    th = profile["thresholds"]
    tags = {"series": series, "placement": placement, "repeat": repeat, "target_n": n}
    stab = profile["stabilize_s"] if stabilize_s is None else stabilize_s
    meas = profile["measure_s"] if measure_s is None else measure_s
    random.seed(profile["seed"] + n)
    async with async_playwright() as pw:
        kw = {"executable_path": chromium} if chromium else {}
        dbrowser = await pw.chromium.launch(headless=True, args=launch_args(media.get("doctor_video"), media.get("doctor_audio")), **kw)
        pbrowser = await pw.chromium.launch(headless=True, args=launch_args(media.get("patient_video"), media.get("patient_audio")), **kw)
        local = None
        if placement == "user":
            # одна врачебная сессия — в видимом браузере на том же компьютере, что и сервис
            local = await pw.chromium.launch(headless=False, args=launch_args(media.get("doctor_video"), media.get("doctor_audio")), **kw)
        pairs = [BrowserPair(i, series, base, admin, cafile) for i in range(n)]
        ctx_opts = {"permissions": ["camera", "microphone"], "viewport": {"width": 1280, "height": 720}, "ignore_https_errors": False}
        starters = []
        for i, pr in enumerate(pairs):
            db = local if (local and i == 0) else dbrowser
            dctx = await db.new_context(**ctx_opts)
            pctx = await pbrowser.new_context(**ctx_opts)
            starters.append(asyncio.create_task(pr.start(dctx, pctx, report, tags)))
            await asyncio.sleep(1.0 / profile["ramp_pairs_per_s"])
        await asyncio.gather(*starters)
        t_end_stab = time.monotonic() + stab
        while time.monotonic() < t_end_stab:
            await asyncio.gather(*[p.collect(report, tags, False) for p in pairs])
            await asyncio.sleep(1.0)
        if series == "E" and impair_cmd:
            subprocess.call(impair_cmd, shell=True)
            report.event(kind="impair_on", cmd=impair_cmd, **tags)
        t_start = time.monotonic()
        outage_done = False
        while time.monotonic() - t_start < meas:
            if series == "E" and not outage_done and time.monotonic() - t_start > meas / 2:
                outage_done = True
                report.event(kind="outage_start", seconds=10, **tags)
                for p in pairs:
                    for pg in (p.d, p.p):
                        try:
                            await pg.context.set_offline(True)
                        except Exception:
                            pass
                await asyncio.sleep(10)
                for p in pairs:
                    for pg in (p.d, p.p):
                        try:
                            await pg.context.set_offline(False)
                        except Exception:
                            pass
                report.event(kind="outage_end", **tags)
            await asyncio.gather(*[p.collect(report, tags, True) for p in pairs])
            ready = sum(1 for p in pairs if p.ready)
            report.sample(**tags, actual_n=ready, pair="all", metric="pairs_ready", value=ready)
            await asyncio.sleep(1.0)
        if series == "E" and restore_cmd:
            subprocess.call(restore_cmd, shell=True)
        await asyncio.gather(*[p.close() for p in pairs])
        for b in (dbrowser, pbrowser, local):
            if b:
                await b.close()

    connect = [p.connect_s for p in pairs if p.connect_s is not None]
    media_first = [p.media_first_s for p in pairs if p.media_first_s is not None]
    rtt = [x for p in pairs for x in p.rtt]
    face_lat = [x for p in pairs for x in p.face_lat]
    tr = [x for p in pairs for x in p.tr_lat]
    match = transcript_match(pairs, labels, meas / profile["speech_cycle_s"]) if series in ("D", "E") else None

    def share(lst):
        return (sum(lst) / len(lst)) if lst else None

    def pair_ok(p):
        if not p.ready or (series != "E" and p.unexpected):
            return False
        if (share(p.fps_ok) or 0) < th["fps_ok_share"] or max(p.loss or [0]) > th["rtp_loss_max"]:
            return False
        if series in ("C", "D", "E") and (share(p.face_ok) or 0) < th["face_ok_share"]:
            return False
        if series in ("D", "E") and ((pct(p.tr_lat, 95) or 99) > th["transcript_p95_s"] or not p.tr_lat):
            return False
        return True

    violated = []
    if sum(1 for p in pairs if p.ready) < n:
        violated.append("активность пар")
    if series != "E" and any(p.unexpected for p in pairs):
        violated.append("незапланированные разрывы")
    if (pct(connect, 95) or 99) > th["connect_p95_s"]:
        violated.append("подключение p95")
    if (pct(media_first, 95) or 99) > th["media_first_p95_s"]:
        violated.append("первое медиа p95")
    if series != "E" and max([x for p in pairs for x in p.loss] or [0]) > th["rtp_loss_max"]:
        violated.append("потери RTP")
    if (pct(rtt, 95) or 0) > th["rtt_p95_ms"]:
        violated.append("RTT p95")
    if min([share(p.fps_ok) or 0 for p in pairs] or [0]) < th["fps_ok_share"]:
        violated.append("частота кадров")
    if max([p.freeze_max for p in pairs] or [0]) > th["freeze_max_s"] and series != "E":
        violated.append("зависания видео")
    if series in ("C", "D", "E"):
        if min([share(p.face_ok) or 0 for p in pairs] or [0]) < th["face_ok_share"]:
            violated.append("частота анализа лица")
        if (pct(face_lat, 95) or 99999) > th["face_latency_p95_ms"]:
            violated.append("задержка рамки p95")
    if series in ("D", "E"):
        if not tr or (pct(tr, 95) or 99) > th["transcript_p95_s"]:
            violated.append("задержка транскрипта p95")
        if match is not None and match < th["transcript_match_min"]:
            violated.append("сопоставление реплик")
    worst = min(pairs, key=lambda p: share(p.fps_ok) or 0) if pairs else None
    row = {**tags, "actual_ok_n": sum(1 for p in pairs if pair_ok(p)), "passed": not violated, "violated": "; ".join(violated),
           "connect_p50_s": pct(connect, 50), "connect_p95_s": pct(connect, 95), "connect_p99_s": pct(connect, 99),
           "rtp_loss_max": max([x for p in pairs for x in p.loss] or [0]), "rtt_p95_ms": pct(rtt, 95),
           "fps_ok_share_min": min([share(p.fps_ok) or 0 for p in pairs] or [0]),
           "freeze_max_s": max([p.freeze_max for p in pairs] or [0]),
           "face_ok_share_min": min([share(p.face_ok) or 0 for p in pairs] or [0]) if series in ("C", "D", "E") else "",
           "face_latency_p95_ms": pct(face_lat, 95), "transcript_p95_s": pct(tr, 95), "transcript_n": len(tr),
           "transcript_timeouts": sum(p.tr_hidden for p in pairs), "transcript_match": match,
           "worst_pair": worst.idx if worst else "", "errors": sum(p.errors for p in pairs)}
    report.summary(row)
    return StepResult(not violated, violated, row)
