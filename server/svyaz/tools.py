"""Служебные команды установки: python -m svyaz.tools <команда>.

    whisper            скачать модель faster-whisper (один раз, нужен интернет)
    vendor             скачать MediaPipe tasks-vision (WASM) и модель лица
    checksums          проверить контрольные суммы моделей по models/checksums.json
    diagnose           отдельная диагностика компонентов
    trust-ca           добавить локальный ЦС в хранилище текущего пользователя (Windows)
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

from .config import ROOT, load_config

MODELS = ROOT / "models"
VENDOR = ROOT / "web" / "vendor" / "tasks-vision"
LOCK = MODELS / "checksums.json"
FACE_URL = "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task"
NPM = "https://registry.npmjs.org/@mediapipe/tasks-vision"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _get(url: str, timeout: int = 120) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "svyaz-setup"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def load_lock() -> dict:
    if LOCK.exists():
        return json.loads(LOCK.read_text(encoding="utf-8"))
    return {}


def save_lock(lock: dict) -> None:
    MODELS.mkdir(exist_ok=True)
    LOCK.write_text(json.dumps(lock, ensure_ascii=False, indent=2), encoding="utf-8")


def cmd_vendor() -> int:
    lock = load_lock()
    MODELS.mkdir(exist_ok=True)
    face = MODELS / "face_landmarker.task"
    if not face.exists():
        print("Скачиваю модель Face Landmarker…")
        face.write_bytes(_get(FACE_URL))
    else:
        print("Модель лица уже есть: models/face_landmarker.task")
    if not (VENDOR / "vision_bundle.mjs").exists():
        version = os.environ.get("TASKS_VISION_VERSION") or lock.get("tasks_vision_version")
        if not version:
            meta = json.loads(_get(NPM))
            version = meta["dist-tags"]["latest"]
        print(f"Скачиваю @mediapipe/tasks-vision {version}…")
        meta = json.loads(_get(f"{NPM}/{version}"))
        tgz = _get(meta["dist"]["tarball"])
        integrity = meta["dist"].get("shasum")
        if integrity and hashlib.sha1(tgz).hexdigest() != integrity:
            print("Контрольная сумма пакета не совпала с реестром npm")
            return 1
        if VENDOR.exists():
            shutil.rmtree(VENDOR)
        VENDOR.mkdir(parents=True)
        with tarfile.open(fileobj=io.BytesIO(tgz), mode="r:gz") as tar:
            for m in tar.getmembers():
                name = m.name.split("/", 1)[-1]
                if not m.isfile() or ".." in name:
                    continue
                if name == "vision_bundle.mjs" or name.startswith("wasm/"):
                    out = VENDOR / name
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_bytes(tar.extractfile(m).read())
        lock["tasks_vision_version"] = version
    files = [face] + sorted(p for p in VENDOR.rglob("*") if p.is_file())
    sums = {str(p.relative_to(ROOT)).replace("\\", "/"): sha256(p) for p in files}
    old = lock.get("files", {})
    changed = [k for k, v in sums.items() if k in old and old[k] != v]
    if changed:
        print("ВНИМАНИЕ: контрольные суммы отличаются от зафиксированных ранее:")
        for k in changed:
            print("   ", k)
        print("Удалите models/checksums.json, только если обновление сделано намеренно.")
        return 1
    lock["files"] = {**old, **sums}
    save_lock(lock)
    print("Контрольные суммы зафиксированы в models/checksums.json")
    return 0


def cmd_checksums() -> int:
    lock = load_lock().get("files", {})
    if not lock:
        print("models/checksums.json отсутствует: выполните setup-web")
        return 1
    bad = 0
    for rel, want in lock.items():
        p = ROOT / rel
        if not p.exists():
            print("нет файла:", rel)
            bad += 1
        elif sha256(p) != want:
            print("не совпадает:", rel)
            bad += 1
    print("Контрольные суммы в порядке" if not bad else f"Ошибок: {bad}")
    return 1 if bad else 0


def cmd_whisper() -> int:
    cfg = load_config()["speech"]
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError:
        print("faster-whisper не установлен")
        return 1
    print(f"Загружаю модель Whisper «{cfg['model']}» (один раз)…")
    os.environ.pop("HF_HUB_OFFLINE", None)
    WhisperModel(cfg["model"], device=cfg["device"], compute_type=cfg["compute_type"], cpu_threads=cfg["cpu_threads"])
    print("Модель Whisper готова")
    return 0


def cmd_diagnose() -> int:
    cfg = load_config()
    ok = True

    def line(name, good, note=""):
        nonlocal ok
        ok &= good
        print(f"  [{'OK' if good else '!!'}] {name}{(' — ' + note) if note else ''}")

    print("Диагностика компонентов «Связь»:")
    line(f"Python {sys.version.split()[0]}", sys.version_info >= (3, 10), "нужен Python 3.10+")
    for mod, why in (("starlette", "веб-сервис"), ("uvicorn", "веб-сервис"), ("cryptography", "сертификаты LAN")):
        try:
            __import__(mod)
            line(mod, True)
        except ImportError:
            line(mod, False, why)
    try:
        import websockets  # noqa: F401
        line("websockets", True)
    except ImportError:
        line("websockets", False, "uvicorn[standard] не установлен: WebSocket не будет работать")
    line("клиент web/dist", (ROOT / "web" / "dist" / "index.html").exists(), "нет собранного клиента")
    line("модель лица", (MODELS / "face_landmarker.task").exists(), "анализ лица будет недоступен")
    line("MediaPipe WASM", (VENDOR / "vision_bundle.mjs").exists(), "анализ лица будет недоступен")
    try:
        import faster_whisper  # noqa: F401
        line("faster-whisper", True)
    except ImportError:
        line("faster-whisper", False, "транскрибация будет недоступна")
    url = cfg.get("anonymizer", "ollama_url")
    try:
        with urllib.request.urlopen(url + "/api/tags", timeout=2) as r:
            names = [m["name"] for m in json.loads(r.read()).get("models", [])]
        model = cfg.get("anonymizer", "model")
        line(f"Ollama {url}", True)
        line(f"модель {model}", any(n.split(":")[0] == model.split(":")[0] and (":" not in model or n == model) for n in names),
             "выполните ollama pull " + model)
    except Exception:
        line(f"Ollama {url}", shutil.which("ollama") is not None,
             "сервис не запущен (run-web запустит его сам)" if shutil.which("ollama") else "Ollama не установлена: очистка недоступна")
    print("Звонок и чат работают даже при недоступных моделях." if not ok else "Все компоненты готовы.")
    return 0


def cmd_trust_ca() -> int:
    ca = ROOT / "certs" / "ca.crt"
    if not ca.exists():
        print("Сертификат ЦС ещё не создан: запустите run-web --lan один раз")
        return 1
    if sys.platform == "win32":
        print("Windows покажет предупреждение о добавлении корневого сертификата — подтвердите его.")
        return subprocess.call(["certutil", "-user", "-addstore", "Root", str(ca)])
    if sys.platform == "darwin":
        print("macOS попросит пароль или Touch ID — подтвердите.")
        return subprocess.call(["security", "add-trusted-cert", "-r", "trustRoot", "-k",
                                os.path.expanduser("~/Library/Keychains/login.keychain-db"), str(ca)])
    print("Добавьте сертификат в доверенные корневые вашей системы и браузера:", ca)
    return 0


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    cmds = {"whisper": cmd_whisper, "vendor": cmd_vendor, "checksums": cmd_checksums, "diagnose": cmd_diagnose,
            "trust-ca": cmd_trust_ca}
    if not argv or argv[0] not in cmds:
        print(__doc__)
        return 2
    return cmds[argv[0]]()


if __name__ == "__main__":
    sys.exit(main())
