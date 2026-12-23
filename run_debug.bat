@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo Starting Zadachnik in debug mode...
if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] .venv not found. Run install.bat first.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" app.py
set "EXIT_CODE=%ERRORLEVEL%"
echo.
echo Exit code: %EXIT_CODE%
echo Logs:
echo   %APPDATA%\BitrixSnap\update.log
echo   %APPDATA%\BitrixSnap\crash.log
pause
exit /b %EXIT_CODE%
