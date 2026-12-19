# Запуск «Связь» на Windows: run-web.cmd --demo | --lan [--ip 192.168.1.20] [--port 8443] [--trust-ca]
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$vpy = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $vpy)) {
    Write-Host "Установка ещё не выполнена: не найдено окружение .venv." -ForegroundColor Red
    Write-Host "Сначала запустите setup-web.cmd (двойной щелчок) и дождитесь слова «Готово»."
    exit 1
}
$env:PYTHONPATH = Join-Path $Root "server"
$env:HF_HUB_OFFLINE = "1"          # после установки модели читаются только локально
$env:PYTHONIOENCODING = "utf-8"
if ($args -contains "--trust-ca") { & $vpy -m svyaz.tools trust-ca; exit $LASTEXITCODE }
& $vpy -m svyaz.tools checksums | Out-Null
if ($LASTEXITCODE -ne 0) { Write-Host "Внимание: контрольные суммы моделей не совпадают или не зафиксированы (python -m svyaz.tools checksums)" -ForegroundColor Yellow }
& $vpy -m svyaz @args
exit $LASTEXITCODE
