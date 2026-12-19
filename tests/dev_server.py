"""Сервис с тестовыми двигателями речи для сквозных проверок интерфейса (не для эксплуатации).
Тестовые двигатели помечаются в /health и в интерфейсе как «ТЕСТОВЫЕ МОДЕЛИ»."""
import os
import sys
import time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from helpers import ServerThread  # noqa: E402
from svyaz.speech.asr import ScriptedEngine  # noqa: E402
from svyaz.speech.anonymizer import ScriptedAnonymizer  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import tempfile  # noqa: E402

lines = ["Здравствуйте, меня зовут Иван Петров.", "Голова болит три дня, принимаю 500 мг парацетамола."] * 50


def resp(text):
    ents = [{"text": n, "type": "NAME"} for n in ("Иван Петров",) if n in text]
    return json.dumps({"entities": ents}, ensure_ascii=False)


port = int(sys.argv[1]) if len(sys.argv) > 1 else 8443
srv = ServerThread(asr=ScriptedEngine(lines, 0.3), anonymizer=ScriptedAnonymizer(resp),
                   overrides={("testing", "test_sources"): True, ("server", "port"): port})
srv.port = port
srv.server.config.port = port
srv.base = f"http://localhost:{port}"
srv.cfg.set("server", "allowed_origins", [f"http://localhost:{port}", f"http://127.0.0.1:{port}"])
srv.cfg.set("server", "public_url", f"http://localhost:{port}")
with srv:
    secret = srv.doctor_secret()
    open(os.path.join(tempfile.gettempdir(), "svyaz_secret"), "w").write(secret)
    print("READY", srv.base, flush=True)
    while True:
        time.sleep(1)
