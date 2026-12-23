@echo off
chcp 65001 >nul
setlocal EnableExtensions

cd /d "%~dp0"
echo ============================================
echo   Задачник — установка для Windows
echo ============================================
echo.

set "PYTHON_CMD="
where py >nul 2>&1
if %errorlevel%==0 (
    py -3 -c "import sys; assert sys.version_info >= (3, 10)" >nul 2>&1
    if %errorlevel%==0 set "PYTHON_CMD=py -3"
)

if not defined PYTHON_CMD (
    where python >nul 2>&1
    if %errorlevel%==0 (
        python -c "import sys; assert sys.version_info >= (3, 10)" >nul 2>&1
        if %errorlevel%==0 set "PYTHON_CMD=python"
    )
)

if not defined PYTHON_CMD (
    echo [ОШИБКА] Не найден Python 3.10 или новее.
    echo Скачайте Python с https://www.python.org/downloads/windows/
    echo При установке обязательно отметьте "Add Python to PATH".
    echo.
    pause
    exit /b 1
)

echo [1/4] Найден интерпретатор: %PYTHON_CMD%
if not exist ".venv\Scripts\python.exe" (
    echo [2/4] Создаю виртуальное окружение .venv...
    %PYTHON_CMD% -m venv .venv
    if errorlevel 1 (
        echo [ОШИБКА] Не удалось создать .venv.
        pause
        exit /b 1
    )
) else (
    echo [2/4] Виртуальное окружение .venv уже существует.
)

echo [3/4] Устанавливаю зависимости...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo [ОШИБКА] Не удалось установить зависимости. Проверьте интернет-соединение.
    pause
    exit /b 1
)

echo [4/4] Создаю ярлык "Задачник" на рабочем столе...
set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"
".venv\Scripts\python.exe" -c "from pathlib import Path; from bitrix_snap.win_integration import create_or_update_desktop_shortcut; create_or_update_desktop_shortcut(Path.cwd())"

echo.
echo Установка завершена!
echo Ярлык "Задачник" с иконкой создан на рабочем столе.
echo Также можно запускать через BitrixSnap.vbs (без окна консоли).
echo.
set /p RUN_NOW="Запустить Задачник прямо сейчас? (Y/N): "
if /i "%RUN_NOW%"=="Y" (
    start "" wscript.exe "%APP_DIR%\BitrixSnap.vbs"
) else if /i "%RUN_NOW%"=="Д" (
    start "" wscript.exe "%APP_DIR%\BitrixSnap.vbs"
)
exit /b 0
