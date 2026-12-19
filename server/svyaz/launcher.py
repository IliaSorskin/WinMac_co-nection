"""Запуск веб-системы «Связь» (раздел 3.2).

    python -m svyaz.launcher --demo     два независимых окна на этом компьютере
    python -m svyaz.launcher --lan      окно врача и HTTPS-адрес для пациента в локальной сети

Ctrl+C закрывает комнаты, соединения и только собственные дочерние процессы."""
from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from .config import ROOT, load_config
from .util import setup_logging

RUN_DIR = ROOT / "run"
CERT_DIR = ROOT / "certs"


def find_browser(prefer: str | None = None) -> str | None:
    cands: list[str] = []
    if sys.platform == "win32":
        pf = [os.environ.get(k, "") for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        chrome = [os.path.join(p, r"Google\Chrome\Application\chrome.exe") for p in pf if p]
        edge = [os.path.join(p, r"Microsoft\Edge\Application\msedge.exe") for p in pf if p]
        cands = edge + chrome if prefer == "edge" else chrome + edge
    elif sys.platform == "darwin":
        cands = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                 "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                 "/Applications/Chromium.app/Contents/MacOS/Chromium"]
    else:
        cands = [shutil.which(n) or "" for n in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge")]
    for c in cands:
        if c and os.path.exists(c):
            return c
    return None


def port_free(host: str, port: int) -> bool:
    s = socket.socket()
    try:
        s.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def ollama_alive(url: str) -> bool:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/api/tags", timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


class Children:
    """Учёт только собственных дочерних процессов."""

    def __init__(self):
        self.procs: list[subprocess.Popen] = []
        self.tmpdirs: list[str] = []

    def spawn(self, args: list[str], env: dict | None = None) -> subprocess.Popen | None:
        flags = 0
        if sys.platform == "win32":
            flags = subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
        try:
            p = subprocess.Popen(args, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 stdin=subprocess.DEVNULL, creationflags=flags)
        except OSError as e:
            print(f"  ! Не удалось запустить {Path(args[0]).name}: {e}")
            return None
        self.procs.append(p)
        return p

    def stop(self) -> None:
        for p in reversed(self.procs):
            if p.poll() is None:
                try:
                    p.terminate()
                except OSError:
                    pass
        deadline = time.time() + 5
        for p in self.procs:
            try:
                p.wait(max(0.1, deadline - time.time()))
            except subprocess.TimeoutExpired:
                p.kill()
        for d in self.tmpdirs:
            shutil.rmtree(d, ignore_errors=True)


def open_window(children: Children, browser: str, url: str, name: str, x: int, extra: list[str] | None = None) -> None:
    profile = tempfile.mkdtemp(prefix=f"svyaz-{name}-")
    children.tmpdirs.append(profile)
    args = [browser, f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
            "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
            f"--window-position={x},40", "--window-size=1280,820", "--new-window"] + (extra or []) + [url]
    children.spawn(args)


def choose_ip(arg_ip: str | None) -> str:
    from .certs import lan_addresses
    if arg_ip:
        return arg_ip
    ips = lan_addresses()
    if not ips:
        print("Не найден адрес локальной сети. Укажите его явно: --ip 192.168.x.y")
        sys.exit(2)
    if len(ips) == 1:
        return ips[0]
    print("Найдено несколько адресов локальной сети:")
    for i, ip in enumerate(ips, 1):
        print(f"  {i}. {ip}")
    while True:
        a = input("Номер адреса для пациента: ").strip()
        if a.isdigit() and 1 <= int(a) <= len(ips):
            return ips[int(a) - 1]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Веб-система «Связь»")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--demo", action="store_true", help="два окна на этом компьютере")
    mode.add_argument("--lan", action="store_true", help="работа в локальной сети по HTTPS")
    ap.add_argument("--ip", help="адрес интерфейса для --lan")
    ap.add_argument("--port", type=int, help="порт (по умолчанию 8443)")
    ap.add_argument("--config", help="путь к web.toml")
    ap.add_argument("--no-browser", action="store_true", help="не открывать окна браузера")
    ap.add_argument("--browser", choices=["chrome", "edge"], help="предпочитаемый браузер")
    ap.add_argument("--no-speech", action="store_true", help="не загружать модели речи")
    ap.add_argument("--load-stand", action="store_true", help="режим нагрузочного стенда (массовый выпуск сессий)")
    args = ap.parse_args(argv)

    setup_logging(os.environ.get("SVYAZ_LOG", "INFO"))
    cfg = load_config(args.config)
    port = args.port or cfg.get("server", "port", 8443)
    cfg.set("server", "port", port)
    if args.no_speech:
        cfg.set("speech", "enabled", False)
    tls = False
    ssl_kw: dict = {}
    if args.demo:
        host = "127.0.0.1"
        base = f"http://localhost:{port}"
        cfg.set("testing", "test_sources", True)  # синтетические источники явно обозначаются
        origins = [base, f"http://127.0.0.1:{port}"]
    else:
        from .certs import ensure_server_cert, fingerprint
        ip = choose_ip(args.ip)
        host = ip
        tls = True
        key_p, crt_p = ensure_server_cert(CERT_DIR, [ip], [h for h in [socket.gethostname()] if 0 < len(h) <= 253 and all(0 < len(x) <= 63 for x in h.split("."))])
        fp = fingerprint(CERT_DIR / "ca.crt").replace(":", "")[:16]
        marker = CERT_DIR / f".trusted-{fp}"
        if sys.platform == "darwin" and not marker.exists():
            print("Добавляю локальный ЦС в «Связку ключей» текущего пользователя.")
            print("macOS попросит пароль или Touch ID — подтвердите, чтобы браузер врача не ругался.")
            rc = subprocess.call(["security", "add-trusted-cert", "-r", "trustRoot", "-k",
                                  os.path.expanduser("~/Library/Keychains/login.keychain-db"), str(CERT_DIR / "ca.crt")])
            if rc == 0:
                marker.write_text("ok")
            else:
                print("  ! Сертификат не добавлен. Повторите: python -m svyaz.tools trust-ca")
        if sys.platform == "win32":
            if not marker.exists():
                print("Добавляю локальный ЦС в доверенные сертификаты текущего пользователя.")
                print("Windows покажет предупреждение безопасности — подтвердите его, чтобы браузер врача не ругался.")
                rc = subprocess.call(["certutil", "-user", "-addstore", "Root", str(CERT_DIR / "ca.crt")],
                                     stdout=subprocess.DEVNULL)
                if rc == 0:
                    marker.write_text("ok")
                else:
                    print("  ! Сертификат не добавлен. Повторите: run-web.cmd --trust-ca")
        ssl_kw = {"ssl_keyfile": str(key_p), "ssl_certfile": str(crt_p)}
        base = f"https://{ip}:{port}"
        origins = [base, f"https://localhost:{port}", f"https://127.0.0.1:{port}"]
    if args.load_stand:
        cfg.set("testing", "bulk_sessions", True)
        cfg.set("testing", "test_sources", True)
    cfg.set("server", "public_url", base)
    cfg.set("server", "allowed_origins", list(set(cfg.get("server", "allowed_origins", []) + origins)))

    if not port_free(host, port):
        print(f"Порт {port} на {host} занят. Остановите прежний запуск или укажите --port.")
        return 2

    children = Children()
    # Ollama слушает только 127.0.0.1:11435
    ourl = cfg.get("anonymizer", "ollama_url")
    if cfg.get("speech", "enabled") and cfg.get("anonymizer", "enabled") and not ollama_alive(ourl):
        exe = shutil.which("ollama")
        if sys.platform == "win32" and not exe:
            p = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe"
            exe = str(p) if p.exists() else None
        if exe:
            env = dict(os.environ, OLLAMA_HOST=ourl.split("//", 1)[-1])
            children.spawn([exe, "serve"], env=env)
            for _ in range(40):
                if ollama_alive(ourl):
                    break
                time.sleep(0.25)
        if not ollama_alive(ourl):
            print("  ! Ollama недоступна: очистка расшифровки будет отключена, звонок и чат работают.")

    import uvicorn
    from .app import create_app

    app = create_app(cfg, tls=tls)
    state = app.state
    RUN_DIR.mkdir(exist_ok=True)
    tok = RUN_DIR / "admin_token"
    tok.write_text(state.admin_token)
    try:
        os.chmod(tok, 0o600)
    except OSError:
        pass
    secret = state.rooms.issue_doctor_secret()

    config = uvicorn.Config(app, host=host, port=port, log_level="warning", ws="auto", lifespan="on",
                            ws_max_size=cfg.get("server", "max_ws_message_bytes", 65536), access_log=False, **ssl_kw)
    server = uvicorn.Server(config)

    print()
    print("=" * 66)
    print(" Связь запущена" + (" · ДЕМОНСТРАЦИЯ на этом компьютере" if args.demo else " · локальная сеть"))
    print("=" * 66)
    print(f"  Окно врача:      {base}/doctor   (секрет врача: {secret})")
    print(f"  Адрес пациента:  {base}/join")
    if tls:
        print(f"  Сертификат ЦС:   {CERT_DIR / 'ca.crt'}")
        print(f"  Отпечаток SHA-256 ЦС для сверки на устройстве пациента:\n    {fingerprint(CERT_DIR / 'ca.crt')}")
        print(f"  Порт TCP {port} должен быть разрешён в брандмауэре для частной сети.")
    if args.demo:
        print("  В окне врача выбрана тестовая камера: одна веб-камера Windows не открывается в двух окнах.")
        print("  Для двух голосов используйте гарнитуру во втором окне или тестовую дорожку WAV.")
    print(f"  Токен администратора стенда: {tok}")
    print("  Остановка: Ctrl+C")
    print()

    async def run():
        task = asyncio.create_task(server.serve())
        while not server.started and not task.done():
            await asyncio.sleep(0.05)
        if server.started and not args.no_browser:
            browser = find_browser(args.browser)
            if browser is None:
                print("  ! Chrome или Edge не найдены. Откройте адреса выше вручную.")
            else:
                local = base
                open_window(children, browser, f"{local}/doctor?dev=synthetic#k={secret}" if args.demo else f"{local}/doctor#k={secret}",
                            "doctor", 0)
                if args.demo:
                    open_window(children, browser, f"{base}/join", "patient", 640)
        await task

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    finally:
        children.stop()
        try:
            tok.unlink()
        except OSError:
            pass
        print("Связь остановлена. Порты и дочерние процессы освобождены.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
