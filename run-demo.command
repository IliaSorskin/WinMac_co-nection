#!/usr/bin/env bash
# macOS: двойной щелчок — демонстрация в двух окнах. Остановка: Ctrl+C в этом окне.
cd "$(dirname "$0")"
bash run-web.sh --demo
echo; read -n 1 -s -r -p "Нажмите любую клавишу, чтобы закрыть окно…"
