# Перенос логики из исходного репозитория (если он найдётся)

Проект написан с нуля по ТЗ, но узлы, которые ТЗ предлагает перенести, вынесены в отдельные модули.
Найдя `ivan_branch` (коммит `eb4398f`), сверяйте и заменяйте по этой таблице — остальной код менять не нужно.

| Узел в старом коде | Модуль здесь | Что сверить |
| --- | --- | --- |
| `Lab_Work_two.py`, `Application` (комнаты, коды, срок, лимит 1000) | `server/svyaz/rooms.py` | алфавит и длина кода, срок, поведение при переполнении |
| `Application.chat`, `Telemedicine_Client/Client.py` (чат, файлы, SHA-256, курсор) | `server/svyaz/chat.py`, `imagecheck.py`, `eventlog.py` | лимиты, форматы, повторы |
| `head_analysis.py`, `MotionTracker`, `AnalysisService` | `web/src/face/motion.ts` и эталон `server/svyaz/motion.py` | пороги и порядок проверок; после правки перегенерировать `tests/fixtures/motion_expected_ts.json` (`node tests/gen_motion_ts.mjs …`) и прогнать `test_motion` |
| `models/face_landmarker.task` | `models/face_landmarker.task` | положите файл из репозитория вместо скачанного и выполните `python -m svyaz.tools vendor` (суммы зафиксируются) |
| `telemed/speech.py`, `SpeechPipeline`, `CallMedia` | `server/svyaz/speech/tracks.py`, `asr.py`, `config/web.toml [speech]` | параметры faster-whisper, пауза 600 мс, 15 с, фильтр тишины |
| `Anonymizer` (промпт и правила) | `server/svyaz/speech/anonymizer.py` (`SYSTEM_PROMPT`, `RULES`, `PROTECTED`) | формулировки промпта, типы сущностей, формат меток |
| `telemed/desktop.py` (компоновка, цвета) | `web/public/styles.css`, `web/src/ui/Call.tsx` | цвета `#141a24/#1c2430/#74ca9b/#e24767` уже взяты из ТЗ; снимки для сравнения — `tests/e2e_browser.py … shots` |
| `tests/`, `scripts/check_desktop.py` | `tests/` | старые тесты запускать на старом коде для сравнения поведения |

Известные риски из ТЗ 1.2 уже учтены: ответ `/frames` нигде не используется; при смене пациента окно
врача очищает чат, черновики, картинки и транскрипт (`session.reset`); потеря фрагмента речи
фиксируется счётчиком и показывается обеим сторонам; звонок и чат работают без моделей; журналы не
содержат кода комнаты, углов и движений.
