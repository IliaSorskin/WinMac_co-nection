#!/usr/bin/env bash
# macOS: двойной щелчок — работа в локальной сети. Остановка: Ctrl+C в этом окне.
cd "$(dirname "$0")"
bash run-web.sh --lan
echo; read -n 1 -s -r -p "Нажмите любую клавишу, чтобы закрыть окно…"
