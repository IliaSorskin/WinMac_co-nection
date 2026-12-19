@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not "%~1"=="" goto run_args

echo.
echo   Связь — выберите режим запуска:
echo     1 — демонстрация: два окна на этом компьютере
echo     2 — работа в локальной сети (пациент на другом компьютере)
echo.
set "MODE=1"
set /p "MODE=Номер [1]: "
if "%MODE%"=="2" (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\run-web.ps1" --lan
) else (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\run-web.ps1" --demo
)
goto done

:run_args
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\run-web.ps1" %*

:done
echo.
echo Окно можно закрыть.
pause
