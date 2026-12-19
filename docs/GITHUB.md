# Публикация на GitHub

## Способ 1 — GitHub Desktop (без командной строки)

1. Установите GitHub Desktop (desktop.github.com) и войдите в свой аккаунт GitHub.
2. File → Add local repository → выберите папку проекта → «create a repository» →
   Name: `svyaz-web`, Git ignore: None (файл `.gitignore` уже есть), License: по желанию.
3. «Commit to main», затем «Publish repository». Снимите галочку «Keep this code private», если
   репозиторий должен быть публичным.
4. На странице репозитория откройте вкладку **Actions** — проверка на Windows, macOS и Linux
   запустится сама. Зелёные галочки = тесты прошли на всех трёх системах.

## Способ 2 — командная строка

```bat
cd путь\к\проекту
git init -b main
git add .
git commit -m "Веб-система «Связь»: первая версия по ТЗ 1.0"
git remote add origin https://github.com/<ваш-логин>/svyaz-web.git
git push -u origin main
```

Пустой репозиторий создаётся заранее на github.com → New repository (без README и .gitignore).

## Что не попадает в репозиторий

`.gitignore` исключает `.venv`, `certs` (закрытые ключи), `run` (токен стенда), скачанные модели и
WASM (`models/*.task`, `web/vendor`), отчёты нагрузки и `requirements.lock.txt` (он свой для каждой
системы). Модели скачивает `setup-web` на каждом компьютере, контрольные суммы фиксируются в
`models/checksums.json` при первой установке.

Значок статуса для README после публикации:
`![Проверка](https://github.com/<ваш-логин>/svyaz-web/actions/workflows/ci.yml/badge.svg)`
