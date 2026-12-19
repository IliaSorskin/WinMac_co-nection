#!/usr/bin/env bash
# macOS, пациент: проверить адрес врача и открыть страницу входа. Python и модели не нужны.
cd "$(dirname "$0")"
read -r -p "Адрес от врача (например, https://192.168.1.20:8443): " ADDR
ADDR="${ADDR%/}"
case "$ADDR" in https://*) ;; *) echo "Адрес должен начинаться с https://"; read -n 1 -s -r; exit 1;; esac
if curl -sf --max-time 5 "$ADDR/health" >/dev/null; then
  echo "Сервис доступен."
  if [ -d "/Applications/Google Chrome.app" ]; then open -a "Google Chrome" "$ADDR/join"; else open "$ADDR/join"; fi
  echo "Код комнаты врач сообщит отдельно."
else
  rc=$?
  if [ $rc -eq 60 ] || [ $rc -eq 35 ]; then
    echo "Сертификат сервиса не доверен. Дважды щёлкните ca.crt от врача, добавьте в «Связку ключей»"
    echo "и в свойствах сертификата выберите «Всегда доверять» (docs/MAC.md)."
  else
    echo "Сервис недоступен. Проверьте сеть, адрес и брандмауэр на компьютере врача."
  fi
fi
read -n 1 -s -r -p "Нажмите любую клавишу, чтобы закрыть окно…"
