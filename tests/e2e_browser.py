"""Сквозная проверка в двух изолированных контекстах Chrome (врач и пациент).

Запуск: python tests/e2e_browser.py http://localhost:8443 <секрет врача> [каталог_снимков]
Использует тестовые камеру и микрофон Chrome (--use-fake-device-for-media-stream);
это синтетические источники, а не физические устройства."""
import asyncio
import os
import sys
import time

from playwright.async_api import async_playwright

BASE, SECRET = sys.argv[1], sys.argv[2]
SHOTS = sys.argv[3] if len(sys.argv) > 3 else None
CHROME = os.environ.get("CHROME", "")
results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""), flush=True)


async def shot(page, name):
    if SHOTS:
        await page.screenshot(path=os.path.join(SHOTS, name + ".png"))


async def main():
    async with async_playwright() as pw:
        kw = dict(headless=True, args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
                                       "--autoplay-policy=no-user-gesture-required"])
        if CHROME:
            kw["executable_path"] = CHROME
        browser = await pw.chromium.launch(**kw)
        dctx = await browser.new_context(viewport={"width": 1366, "height": 768}, permissions=["camera", "microphone"])
        pctx = await browser.new_context(viewport={"width": 1366, "height": 768}, permissions=["camera", "microphone"])
        d = await dctx.new_page()
        p = await pctx.new_page()
        errors = []
        for pg, who in ((d, "doctor"), (p, "patient")):
            pg.on("pageerror", lambda e, who=who: errors.append(f"{who}: {e}"))

        # --- вход врача по одноразовому секрету
        await d.goto(f"{BASE}/doctor#k={SECRET}")
        await d.get_by_role("button", name="Создать комнату").wait_for(timeout=8000)
        check("секрет удалён из адресной строки", "#k=" not in d.url, d.url)
        await shot(d, "01-doctor-home")
        await d.get_by_role("button", name="Создать комнату").click()
        code_el = d.locator(".code b")
        await code_el.wait_for(timeout=8000)
        code = (await code_el.inner_text()).strip()
        check("комната создана, код из 6 символов 0-9A-F", len(code) == 6 and all(ch in "0123456789ABCDEF" for ch in code), code)

        # --- повторное использование секрета запрещено
        p2 = await (await browser.new_context()).new_page()
        await p2.goto(f"{BASE}/doctor#k={SECRET}")
        await p2.get_by_text("недействителен").wait_for(timeout=8000)
        check("одноразовый секрет нельзя использовать второй раз", True)

        # --- пациент: неверный код, затем верный в нижнем регистре с пробелами
        await p.goto(f"{BASE}/join")
        await p.get_by_label("Код комнаты от врача").fill("ZZZZZZ")
        await p.get_by_role("button", name="Войти").click()
        await p.get_by_role("alert").wait_for(timeout=5000)
        check("неверный формат кода отклонён с понятным сообщением", "0–9" in await p.get_by_role("alert").inner_text())
        await shot(p, "02-patient-bad-code")
        await p.get_by_label("Код комнаты от врача").fill(f"  {code.lower()} ")
        await p.get_by_role("button", name="Повторить").click()
        await p.locator(".call").wait_for(timeout=8000)
        check("пациент вошёл по коду в нижнем регистре", True)

        # --- камера и микрофон при входе выключены
        mic_txt = await p.locator(".controls button").first.inner_text()
        check("при входе микрофон выключен", "выкл" in mic_txt, mic_txt)

        # --- включить устройства с обеих сторон
        for pg in (d, p):
            await pg.get_by_role("button", name="Камера выкл.").click()
            await pg.get_by_role("button", name="Микрофон выкл.").click()
        await d.get_by_text("Соединение установлено").wait_for(timeout=20000)
        await p.get_by_text("Соединение установлено").wait_for(timeout=20000)
        check("WebRTC: соединение установлено у обоих", True)
        await asyncio.sleep(3)
        vstate = await d.evaluate("""async () => {
            const c = window.__svyazCall; const st = await c.rtc.stats();
            return {fd: st?.inbound?.video?.framesDecoded || 0, ar: st?.inbound?.audio?.totalSamplesReceived || 0,
                    w: st?.inbound?.video?.frameWidth, h: st?.inbound?.video?.frameHeight};
        }""")
        check("врач декодирует видео пациента", vstate["fd"] > 10, str(vstate))
        check("врач получает звук пациента", vstate["ar"] > 1000, str(vstate))
        pstate = await p.evaluate("async () => { const st = await window.__svyazCall.rtc.stats(); return st?.inbound?.video?.framesDecoded || 0 }")
        check("пациент декодирует видео врача", pstate > 10, str(pstate))
        await shot(d, "03-doctor-call")
        await shot(p, "04-patient-call")

        # --- чат: HTML показывается как текст, доставка в обе стороны
        t0 = time.time()
        box = p.get_by_label("Текст сообщения")
        await box.fill("<b>жирный?</b> & <script>alert(1)</script>")
        await box.press("Enter")
        await d.locator(".msg .text").filter(has_text="<b>жирный?</b>").wait_for(timeout=5000)
        check("чат: сообщение пациента доставлено врачу, разметка не исполняется", await d.locator(".msg b").count() == 0,
              f"{(time.time()-t0)*1000:.0f} мс")
        await d.get_by_label("Текст сообщения").fill("Ответ врача")
        await d.get_by_role("button", name="Отправить").click()
        await p.locator(".msg .text").filter(has_text="Ответ врача").wait_for(timeout=5000)
        check("чат: ответ врача доставлен пациенту", True)
        # 4001 байт отклоняется кнопкой и счётчиком
        await box.fill("я" * 2001)  # 4002 байта UTF-8
        dis = await p.get_by_role("button", name="Отправить").is_disabled()
        check("чат: 4001+ байт нельзя отправить", dis)
        await box.fill("")

        # --- изображение PNG
        import base64, struct, zlib
        def png(w, h):
            raw = b"".join(b"\x00" + bytes([200, 80, 80]) * w for _ in range(h))
            def chunk(t, d):
                return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
            return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")
        import tempfile
        path = os.path.join(tempfile.gettempdir(), "svyaz-test-image.png")
        open(path, "wb").write(png(320, 200))
        async with p.expect_file_chooser() as fc:
            await p.get_by_role("button", name="Изображение…").click()
        await (await fc.value).set_files(path)
        await d.locator(".msg img").first.wait_for(timeout=10000)
        sha_ok = await d.evaluate("() => window.__svyazCall.testStats.chatRecv.some(r => r.shaOk)")
        check("изображение доставлено, SHA-256 у получателя совпал", sha_ok)

        # --- транскрибация: запрос врача, согласие пациента
        await d.get_by_role("tab", name="Транскрипт").click()
        await d.get_by_role("button", name="Включить транскрибацию").click()
        await p.get_by_role("dialog").wait_for(timeout=5000)
        await shot(p, "05-patient-consent")
        check("пациент видит запрос согласия", True)
        await p.get_by_role("button", name="Разрешить").click()
        await d.get_by_text("Идёт транскрибация обеих дорожек").wait_for(timeout=5000)
        try:
            await p.locator(".rec").first.wait_for(timeout=5000)
            check("после согласия обе стороны видят индикатор", True)
        except Exception as e:
            check("после согласия обе стороны видят индикатор", False, str(e)[:120])
        try:
            await d.locator(".seg .seg-text").first.wait_for(timeout=20000)
            txt = await d.locator(".seg .seg-text").first.inner_text()
            check("реплика опубликована очищенной (имя скрыто)", "Иван" not in txt, txt)
        except Exception as e:
            check("реплика опубликована", False, str(e))
        await p.get_by_role("tab", name="Транскрипт").click()
        n_p = await p.locator(".seg").count()
        check("пациент тоже видит реплики", n_p >= 1, str(n_p))
        await shot(d, "06-doctor-transcript")
        # пациент не может отправить команду врача
        r = await p.evaluate("() => window.__svyazCall.ch.command('transcript.stop').then(()=>'ok', e=>e.code)")
        check("команда врача от пациента отклонена", r == "forbidden", r)
        await p.get_by_role("button", name="Отозвать согласие").click()
        await d.get_by_text("Транскрибация выключена").wait_for(timeout=5000)
        check("отзыв согласия останавливает транскрибацию", True)

        # --- выход пациента: окно врача очищается
        await p.get_by_role("button", name="Выйти").click()
        await p.get_by_text("Консультация завершена").wait_for(timeout=5000)
        await d.get_by_text("Ожидание пациента").wait_for(timeout=8000)
        await d.get_by_role("tab", name="Чат").click()
        n = await d.locator(".msg").count()
        check("после выхода пациента чат врача очищен", n == 0, str(n))
        await shot(d, "07-doctor-after-patient-left")

        # --- новый пациент входит в ту же комнату и не видит прежний сеанс
        p3ctx = await browser.new_context(permissions=["camera", "microphone"])
        p3 = await p3ctx.new_page()
        await p3.goto(f"{BASE}/join")
        await p3.get_by_label("Код комнаты от врача").fill(code)
        await p3.get_by_role("button", name="Войти").click()
        await p3.locator(".call").wait_for(timeout=8000)
        await asyncio.sleep(1)
        check("новый пациент не видит прежние сообщения", await p3.locator(".msg").count() == 0)

        # --- врач завершает
        d.on("dialog", lambda dlg: asyncio.ensure_future(dlg.accept()))
        await d.get_by_role("button", name="Завершить").click()
        await d.get_by_text("Консультация завершена").wait_for(timeout=5000)
        await p3.get_by_text("Консультация завершена").wait_for(timeout=8000)
        check("завершение врачом закрывает комнату для обоих", True)
        check("ошибок JavaScript нет", not errors, "; ".join(errors[:3]))
        await browser.close()
    failed = [r for r in results if not r[1]]
    print(f"\nИтого: {len(results) - len(failed)} из {len(results)} проверок пройдено")
    return 1 if failed else 0

sys.exit(asyncio.run(main()))
