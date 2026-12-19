# Установка веб-системы «Связь» на Windows. Запуск: setup-web.cmd [-NoSpeech] [-NoFace]
param([switch]$NoSpeech, [switch]$NoFace, [switch]$NoOllama)
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$results = [ordered]@{}

function Step($name) { Write-Host ""; Write-Host "==> $name" -ForegroundColor Green }
function Note($ok, $name, $msg) { $results[$name] = @($ok, $msg) }

Step "Поиск Python 3.10+"
$py = $null
foreach ($cand in @(@("py", "-3.11"), @("py", "-3.12"), @("py", "-3.13"), @("py", "-3"), @("python"))) {
    try {
        $v = & $cand[0] $cand[1..9] -c "import sys;print('%d.%d'%sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -eq 0 -and [version]$v -ge [version]"3.10") { $py = $cand; break }
    } catch {}
}
if (-not $py) {
    Write-Host "Python 3.10+ не найден. Установите Python 3.11 с python.org (отметьте «Add python.exe to PATH»)" -ForegroundColor Red
    Write-Host "или выполните:  winget install Python.Python.3.11"
    exit 1
}
Write-Host "Python: $($py -join ' ') ($v)"

Step "Виртуальное окружение .venv"
if (-not (Test-Path ".venv\Scripts\python.exe")) { & $py[0] $py[1..9] -m venv .venv }
$vpy = Join-Path $Root ".venv\Scripts\python.exe"
& $vpy -m pip install --upgrade pip --quiet
if (Test-Path "requirements.lock.txt") {
    Write-Host "Установка по зафиксированному списку requirements.lock.txt"
    & $vpy -m pip install -r requirements.lock.txt
} else {
    & $vpy -m pip install -r requirements-web.txt
    if (-not $NoSpeech) { & $vpy -m pip install -r requirements-speech.txt }
    & $vpy -m pip freeze | Out-File -Encoding utf8 requirements.lock.txt
    Write-Host "Версии зафиксированы в requirements.lock.txt"
}
if ($LASTEXITCODE -ne 0) { Write-Host "Ошибка установки пакетов" -ForegroundColor Red; exit 1 }
$env:PYTHONPATH = Join-Path $Root "server"

if (-not $NoFace) {
    Step "MediaPipe и модель лица"
    & $vpy -m svyaz.tools vendor
    Note ($LASTEXITCODE -eq 0) "Анализ лица" "модель и WASM загружаются с этого компьютера, без внешнего CDN"
}

if (-not $NoSpeech) {
    Step "Модель распознавания Whisper"
    & $vpy -m svyaz.tools whisper
    Note ($LASTEXITCODE -eq 0) "Whisper" "модель small, CPU int8"
}

if (-not $NoSpeech -and -not $NoOllama) {
    Step "Ollama и модель очистки qwen3:4b"
    $ollama = (Get-Command ollama -ErrorAction SilentlyContinue).Source
    if (-not $ollama -and (Test-Path "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe")) { $ollama = "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe" }
    if (-not $ollama) {
        Write-Host "Ollama не установлена."
        $a = Read-Host "Установить через winget сейчас? (y/n)"
        if ($a -eq "y") {
            winget install --id Ollama.Ollama -e --accept-source-agreements --accept-package-agreements
            $ollama = "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe"
        }
    }
    if ($ollama -and (Test-Path $ollama)) {
        $env:OLLAMA_HOST = "127.0.0.1:11435"
        $srv = Start-Process -FilePath $ollama -ArgumentList "serve" -PassThru -WindowStyle Hidden
        Start-Sleep -Seconds 3
        & $ollama pull qwen3:4b
        $okPull = ($LASTEXITCODE -eq 0)
        Stop-Process -Id $srv.Id -ErrorAction SilentlyContinue
        Note $okPull "Ollama" "qwen3:4b, только 127.0.0.1:11435"
    } else {
        Note $false "Ollama" "не установлена: транскрибация будет без очистки и потому недоступна; звонок и чат работают"
    }
}

Step "Клиент"
if (-not (Test-Path "web\dist\index.html")) {
    if (Get-Command node -ErrorAction SilentlyContinue) { node web\build.mjs } else { Write-Host "Нет web\dist и Node.js для сборки" -ForegroundColor Red }
}
Note (Test-Path "web\dist\index.html") "Веб-клиент" "собранный web\dist"

Step "Итог"
& $vpy -m svyaz.tools diagnose
foreach ($k in $results.Keys) {
    $ok, $msg = $results[$k]
    $c = if ($ok) { "Green" } else { "Yellow" }
    Write-Host ("  [{0}] {1} — {2}" -f ($(if ($ok) {"OK"} else {"!!"})), $k, $msg) -ForegroundColor $c
}
Write-Host ""
Write-Host "Готово. Демонстрация: run-web.cmd --demo    Работа в сети: run-web.cmd --lan"
