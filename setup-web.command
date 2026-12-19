#!/usr/bin/env bash
# macOS: двойной щелчок — установка «Связь». Если система не даёт открыть файл:
# правый щелчок → «Открыть» (или в Терминале: xattr -d com.apple.quarantine *.command)
cd "$(dirname "$0")"
bash setup-web.sh
echo; read -n 1 -s -r -p "Готово. Нажмите любую клавишу, чтобы закрыть окно…"
