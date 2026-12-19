# Нагрузочные испытания (раздел 6)

## Подготовка

1. Установите зависимости стенда: `.venv\Scripts\pip install -r requirements-load.txt` и
   `.venv\Scripts\python -m playwright install chromium` (или укажите `--chromium` путь к Chrome).
2. Подготовьте медиа (нужен ffmpeg):
   ```bat
   python loadtest\make_media.py video --input patient_clip.mp4 --out loadtest\media\patient.y4m
   python loadtest\make_media.py synthetic-video --out loadtest\media\doctor.y4m
   python loadtest\make_media.py speech --doctor-dir phrases\doctor --patient-dir phrases\patient --out loadtest\media
   ```
   В каталогах фраз — записанные WAV по 3–6 с и рядом `<имя>.txt` с контрольными словами через
   запятую. Скрипт собирает 60-секундный цикл (врач 24 с, пациент 24 с, из них 6 с одновременно,
   18 с тишины) и пишет `labels.json` и `media.json` с хешами входных файлов.
3. Запустите сервис в режиме стенда: `run-web.cmd --lan --load-stand --no-browser` (или `--demo`
   для генераторов на этом же компьютере). Токен стенда — в `run\admin_token`.

## Запуск

```bat
set PYTHONPATH=server
python loadtest\capacity.py --series A --base https://192.168.1.20:8443 --cafile certs\ca.crt --resources
python loadtest\capacity.py --series B --base ... --media loadtest\media\media.json --resources
python loadtest\capacity.py --series C --base ... --media loadtest\media\media.json
python loadtest\capacity.py --series D --base ... --media loadtest\media\media.json --labels loadtest\media\labels.json
python loadtest\capacity.py --series D --placement user ...      rem одна сессия врача в окне на компьютере сервиса
python loadtest\capacity.py --series E --e-capacity <N из D> --impair-cmd "<команда потерь 2%/задержки 50 мс>" --restore-cmd "<команда отмены>"
```

Все серии пишут в один каталог `reports/load/<дата>-<commit>/`, если указать один и тот же `--out`.
Порядок соответствует 6.4: 1, 2, 4, … до первого нарушения → двоичный поиск → N и N+1 по три раза →
30-минутное подтверждение (`--no-confirm` — пропустить). Стабилизация 2 мин, замер 10 мин,
подъём — одна пара в секунду; пороги фиксируются в `profile.json` до замеров.

Графики перестраиваются из сохранённых данных без нагрузки:
`python loadtest\plot_report.py reports\load\<каталог>`.

## Ограничения генераторов

- Ухудшение сети для серии E задаётся внешними командами (на Linux — `tc qdisc … netem loss 2% delay 50ms`,
  на Windows — Clumsy и аналоги). Средства Chromium не влияют на трафик WebRTC; обрыв на 10 с
  моделируется отключением сети в контекстах браузеров.
- Сопоставление реплик (≥ 98 %) выполняется по роли и контрольным словам размеченных фраз за
  контрольный интервал; задержка транскрипта считается от конца фрагмента на единой шкале сеанса
  (часы клиентов приведены к часам сервиса по контрольному обмену, метод указан в отчёте).
- Если упирается генератор (CPU > 85 % на машине браузеров, частота источников ниже 15 к/с),
  распределите клиентов на больше машин и повторите: вывод тогда — «подтверждено не менее N».
- В песочнице разработки две пары браузеров с видео уже загружают 2 ядра на ~65 %, поэтому
  пример в `docs/load-pipeline-check/` проверяет только конвейер и не является результатом приёмки.
