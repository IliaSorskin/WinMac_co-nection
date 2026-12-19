# Пациент: открыть страницу входа «Связь» в браузере. Установка Python, Node.js, Whisper и Ollama не требуется.
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$addr = Read-Host "Адрес от врача (например, https://192.168.1.20:8443)"
$addr = $addr.Trim().TrimEnd("/")
if ($addr -notmatch "^https://") { Write-Host "Адрес должен начинаться с https://" -ForegroundColor Red; Read-Host "Enter — выход"; exit 1 }
try {
    $r = Invoke-WebRequest -UseBasicParsing -Uri "$addr/health" -TimeoutSec 5
    Write-Host "Сервис доступен." -ForegroundColor Green
} catch {
    $m = $_.Exception.Message
    if ($m -match "trust|доверия|SSL|TLS|сертификат") {
        Write-Host "Сертификат сервиса не доверен на этом компьютере. Установите ca.crt от врача по инструкции docs\WINDOWS-PATIENT.md." -ForegroundColor Red
    } else {
        Write-Host "Сервис недоступен: $m" -ForegroundColor Red
        Write-Host "Проверьте, что оба компьютера в одной сети, адрес введён верно, а на компьютере врача разрешён порт в брандмауэре."
    }
    Read-Host "Enter — выход"; exit 1
}
$edge = "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"
$chrome = "$env:ProgramFiles\Google\Chrome\Application\chrome.exe"
if (Test-Path $chrome) { Start-Process $chrome "$addr/join" }
elseif (Test-Path $edge) { Start-Process $edge "$addr/join" }
else { Start-Process "$addr/join" }
Write-Host "Код комнаты врач сообщит отдельно."
