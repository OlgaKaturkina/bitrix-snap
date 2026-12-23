@echo off
chcp 65001 >nul
setlocal EnableExtensions

cd /d "%~dp0"
echo ============================================
echo   Задачник — обновление с GitHub Releases
echo ============================================
echo.

if not exist ".venv\Scripts\python.exe" (
    echo [ОШИБКА] Не найдено окружение .venv. Сначала запустите install.bat.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" -m bitrix_snap.updater
set "UPD_CODE=%ERRORLEVEL%"
echo.
if not "%UPD_CODE%"=="0" (
    echo [ОШИБКА] Обновление завершилось с кодом %UPD_CODE%.
    echo Проверьте лог: %APPDATA%\BitrixSnap\update.log
    pause
    exit /b %UPD_CODE%
)
pause
exit /b 0
