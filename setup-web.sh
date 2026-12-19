#!/usr/bin/env bash
# Установка «Связь» на macOS/Linux: bash setup-web.sh [--no-speech]
set -euo pipefail
cd "$(dirname "$0")"
NO_SPEECH=0; [[ "${1:-}" == "--no-speech" ]] && NO_SPEECH=1
PY=$(command -v python3.11 || command -v python3.12 || command -v python3.13 || command -v python3 || true)
[[ -z "$PY" ]] && { echo "Нужен Python 3.10+ (brew install python@3.11)"; exit 1; }
"$PY" -c 'import sys; assert sys.version_info >= (3,10)' || { echo "Нужен Python 3.10+"; exit 1; }
[[ -x .venv/bin/python ]] || "$PY" -m venv .venv
VPY=.venv/bin/python
$VPY -m pip install --upgrade pip -q
if [[ -f requirements.lock.txt ]]; then $VPY -m pip install -r requirements.lock.txt
else
  $VPY -m pip install -r requirements-web.txt
  [[ $NO_SPEECH == 1 ]] || $VPY -m pip install -r requirements-speech.txt
  $VPY -m pip freeze > requirements.lock.txt
fi
export PYTHONPATH="$PWD/server"
$VPY -m svyaz.tools vendor || echo "!! анализ лица будет недоступен"
if [[ $NO_SPEECH == 0 ]]; then
  $VPY -m svyaz.tools whisper || echo "!! Whisper недоступен"
  if command -v ollama >/dev/null; then
    OLLAMA_HOST=127.0.0.1:11435 ollama serve >/dev/null 2>&1 & OP=$!
    sleep 3; OLLAMA_HOST=127.0.0.1:11435 ollama pull qwen3:4b || true; kill $OP 2>/dev/null || true
  else echo "!! Ollama не установлена (brew install ollama): очистка недоступна"; fi
fi
[[ -f web/dist/index.html ]] || { command -v node >/dev/null && node web/build.mjs; }
$VPY -m svyaz.tools diagnose
echo "Готово: bash run-web.sh --demo  |  bash run-web.sh --lan"
