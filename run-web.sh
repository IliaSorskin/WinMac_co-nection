#!/usr/bin/env bash
# Запуск «Связь»: bash run-web.sh --demo | --lan [--ip 192.168.1.20]
set -euo pipefail
cd "$(dirname "$0")"
[[ -x .venv/bin/python ]] || { echo "Сначала: bash setup-web.sh"; exit 1; }
export PYTHONPATH="$PWD/server" HF_HUB_OFFLINE=1
.venv/bin/python -m svyaz.tools checksums >/dev/null || echo "Внимание: контрольные суммы моделей не совпадают"
exec .venv/bin/python -m svyaz "$@"
