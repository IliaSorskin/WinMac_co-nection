"""Подготовка тестовых медиафайлов для серий B–E (раздел 6.2). Нужен ffmpeg.

    python loadtest/make_media.py video --input patient_clip.mp4 --out loadtest/media/patient.y4m
    python loadtest/make_media.py synthetic-video --out loadtest/media/doctor.y4m
    python loadtest/make_media.py speech --doctor-dir phrases/doctor --patient-dir phrases/patient --out loadtest/media

speech: собирает 60-секундный цикл из записанных фраз (WAV по 3–6 с): врач говорит 24 с,
пациент 24 с, из них 6 с одновременно, 18 с тишины. Расписание одинаково во всех повторах
(фиксированный seed). Рядом с каждой фразой положите текстовый файл <имя>.txt с контрольными
словами через запятую. Результат: doctor.wav, patient.wav, labels.json, media.json с хешами."""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import shutil
import subprocess
import sys
import wave
from pathlib import Path

RATE = 48000  # Chromium читает WAV для поддельного микрофона; 48 кГц моно, 16 бит


def need_ffmpeg():
    if not shutil.which("ffmpeg"):
        sys.exit("Нужен ffmpeg (Windows: winget install Gyan.FFmpeg)")


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def cmd_video(a):
    need_ffmpeg()
    subprocess.check_call(["ffmpeg", "-y", "-i", a.input, "-vf", "scale=640:480,fps=15", "-pix_fmt", "yuv420p",
                           "-t", str(a.seconds), a.out])


def cmd_synth(a):
    need_ffmpeg()
    subprocess.check_call(["ffmpeg", "-y", "-f", "lavfi", "-i", f"testsrc2=size=640x480:rate=15:duration={a.seconds}",
                           "-pix_fmt", "yuv420p", a.out])


def read_wav(p: Path) -> bytes:
    need_ffmpeg()
    out = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(p), "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"])
    return out


def cmd_speech(a):
    rng = random.Random(a.seed)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    roles = {"doctor": sorted(Path(a.doctor_dir).glob("*.wav")), "patient": sorted(Path(a.patient_dir).glob("*.wav"))}
    if not roles["doctor"] or not roles["patient"]:
        sys.exit("Нужны WAV-фразы для обеих ролей")
    cycle = 60.0
    # расписание: врач 0–24 с, пациент 18–42 с (6 с одновременно), 42–60 тишина
    windows = {"doctor": (0.0, 24.0), "patient": (18.0, 42.0)}
    tracks = {r: bytearray(int(cycle * RATE) * 2) for r in roles}
    labels = []
    for role, files in roles.items():
        t, end = windows[role]
        files = files[:]
        rng.shuffle(files)
        i = 0
        while t < end - 1.0 and files:
            f = files[i % len(files)]
            pcm = read_wav(f)
            dur = len(pcm) / 2 / RATE
            if t + dur > end:
                break
            s = int(t * RATE) * 2
            tracks[role][s:s + len(pcm)] = pcm
            kw_file = f.with_suffix(".txt")
            kws = [k.strip() for k in kw_file.read_text(encoding="utf-8").split(",") if k.strip()] if kw_file.exists() else []
            labels.append({"role": role, "start_s": round(t, 3), "end_s": round(t + dur, 3), "file": f.name, "keywords": kws})
            t += dur + rng.uniform(0.4, 0.9)
            i += 1
    media = {}
    for role, pcm in tracks.items():
        p = out / f"{role}.wav"
        with wave.open(str(p), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes(bytes(pcm))
        media[f"{role}_audio"] = str(p.resolve())
    for k in ("doctor_video", "patient_video"):
        p = out / (k.split("_")[0] + ".y4m")
        if p.exists():
            media[k] = str(p.resolve())
    (out / "labels.json").write_text(json.dumps(labels, ensure_ascii=False, indent=2), encoding="utf-8")
    media["hashes"] = {Path(v).name: sha(Path(v)) for k, v in media.items() if isinstance(v, str)}
    (out / "media.json").write_text(json.dumps(media, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Готово: {len(labels)} фраз в цикле, файлы в {out}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("video")
    v.add_argument("--input", required=True)
    v.add_argument("--out", required=True)
    v.add_argument("--seconds", type=int, default=120)
    s = sub.add_parser("synthetic-video")
    s.add_argument("--out", required=True)
    s.add_argument("--seconds", type=int, default=120)
    sp = sub.add_parser("speech")
    sp.add_argument("--doctor-dir", required=True)
    sp.add_argument("--patient-dir", required=True)
    sp.add_argument("--out", required=True)
    sp.add_argument("--seed", type=int, default=20261218)
    a = ap.parse_args()
    {"video": cmd_video, "synthetic-video": cmd_synth, "speech": cmd_speech}[a.cmd](a)


if __name__ == "__main__":
    main()
