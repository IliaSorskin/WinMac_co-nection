# API версии 1

Все ответы об ошибках: `{"error": {"code": "...", "message": "русский текст"}}`, коды HTTP 400, 401,
403, 404, 409, 413, 429, 503. Ответы API — с `Cache-Control: no-store`.

| Метод и путь | Назначение | Условия |
| --- | --- | --- |
| `POST /api/v1/doctor/session` `{secret}` | Обменять одноразовый секрет на сессию врача | секрет из лаунчера |
| `GET /api/v1/session` | Роль, комната, CSRF текущей сессии | сессия |
| `POST /api/v1/rooms` | Создать комнату → `{room_id, code, expires_in, patient_url}` | врач |
| `POST /api/v1/join` `{code}` | Обменять код на сессию пациента | свободное место, действующий код; 5 неудач/мин с адреса |
| `GET /api/v1/rooms/{id}/state` | Роль, epoch, статусы, курсор событий | участник |
| `POST /api/v1/rooms/{id}/leave` | Выйти; врач закрывает комнату | повтор безопасен |
| `POST /api/v1/rooms/{id}/images` `{size, mime, sha256, name}` | Зарезервировать загрузку | активная пара |
| `PUT /api/v1/rooms/{id}/images/{file_id}` + `Upload-Offset` | Часть файла → `{next_offset, done}` | владелец; 409 при неверном смещении |
| `GET /api/v1/rooms/{id}/images/{file_id}` | Готовый файл (`?download=1`, `?status=1`) | участник текущего сеанса |
| `DELETE /api/v1/rooms/{id}/images/{file_id}` | Отменить незавершённую загрузку | владелец |
| `WSS /api/v1/rooms/{id}/events?cursor=&epoch=` | События | участник |
| `WSS /api/v1/rooms/{id}/audio` | Сообщение `{"type":"bind","run_id","clock_offset_ms"}`, затем двоичные пакеты | активный запуск и согласие |
| `GET /health` | Готовность; подробности — с `Authorization: Bearer <токен стенда>` | — |
| `GET /metrics` | Агрегированные метрики | токен стенда |
| `POST /api/v1/test/doctor-secret` | Массовый выпуск секретов врача | только `--load-stand` и токен |

## События WSS

Клиент → сервис: `{"type", "request_id"?, "payload"}`. Команды с `request_id` подтверждаются `ack`
(повтор с тем же ID — прежнее подтверждение; с другим содержимым — `error` 409).

| Тип | Кто | Примечание |
| --- | --- | --- |
| `ping` → `pong` | оба | каждые 5 с, оценка смещения часов |
| `rtc.offer`, `rtc.answer`, `rtc.ice`, `rtc.restart` | оба | эфемерные, с `attempt` |
| `media.state` | оба | состояние камеры и микрофона |
| `chat.send` → `chat.message` | оба | ≤ 4000 байт UTF-8, только при активной паре |
| `transcript.start`, `transcript.stop` | только врач | |
| `consent.grant`, `consent.revoke` `{feature: transcript\|face}` | только пациент | |
| `face.request`, `face.recalibrate` | только врач | |
| `face.update`, `face.state` | только пациент | ≤ 12 Гц, только при согласии, белый список полей |

Сервис → клиенты: `hello`, `participant.state`, `pair.ready`, `session.reset` (смена пациента),
`room.warning` (за 5 минут), `room.closed`, `transcript.state`, `transcript.segment`,
`transcript.gap`, `face.state`, `error`, `ack`. Долговечные события имеют `event_id` и
воспроизводятся по курсору после переподключения.

Пример реплики:

```json
{"v":1,"type":"transcript.segment","room_id":"room-…","epoch":2,"run_id":"run-…","event_id":87,
 "payload":{"segment_id":"seg-14","role":"patient","start_ms":24000,"end_ms":26800,
            "text":"Меня зовут [ИМЯ_1]. Боль появилась три дня назад.","gap_before":false,
            "timing":{"queue_ms":120,"asr_ms":1830,"anon_ms":950,"server_lag_ms":2950}}}
```

При ошибке очистки: `"text": null, "hidden": true, "reason": "timeout"` — исходный текст не передаётся.

## Аудиопакет (`/audio`)

`"SVA1"` · `uint32` номер первого блока · `float64` время захвата (мс, часы клиента) · `uint16` число
блоков · PCM mono int16 LE 16 000 Гц, блоки по 320 отсчётов (640 байт). Клиент шлёт 5 блоков раз в
100 мс: 3200 байт звука, 32 000 байт/с на дорожку.
