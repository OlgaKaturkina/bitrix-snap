"""Интеграция с Windows 11: AppUserModelID, системная тема, DWM-заголовок окна и ярлык."""

from __future__ import annotations

import ctypes
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

from . import APP_NAME

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1 = 19
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_ROUND = 2


def _ps_quote(value: Path | str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def set_windows_app_id(app_id: str) -> bool:
    """Назначает AppUserModelID, чтобы панель задач и уведомления Windows 11 показывали «Задачник»."""
    if os.name != "nt" or not app_id:
        return False
    try:
        func = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        func.argtypes = [ctypes.c_wchar_p]
        func.restype = ctypes.c_long
        return int(func(app_id)) == 0
    except Exception:
        return False


def detect_windows_dark_mode() -> Optional[bool]:
    """Определяет системную тему Windows по реестру AppsUseLightTheme."""
    if os.name != "nt":
        return None
    try:
        import winreg

        key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return int(value) == 0
    except Exception:
        return None


def apply_windows_titlebar_theme(hwnd: int, dark: bool) -> bool:
    """Применяет тёмный/светлый заголовок окна и скруглённые углы Windows 11 через DWM API."""
    if os.name != "nt" or not hwnd:
        return False
    try:
        func = ctypes.windll.dwmapi.DwmSetWindowAttribute
        func.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
        func.restype = ctypes.c_long

        use_dark = ctypes.c_int(1 if dark else 0)
        res = func(
            ctypes.c_void_p(hwnd),
            ctypes.c_uint(DWMWA_USE_IMMERSIVE_DARK_MODE),
            ctypes.byref(use_dark),
            ctypes.sizeof(use_dark),
        )
        if res != 0:
            func(
                ctypes.c_void_p(hwnd),
                ctypes.c_uint(DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1),
                ctypes.byref(use_dark),
                ctypes.sizeof(use_dark),
            )
        corner_pref = ctypes.c_int(DWMWCP_ROUND)
        func(
            ctypes.c_void_p(hwnd),
            ctypes.c_uint(DWMWA_WINDOW_CORNER_PREFERENCE),
            ctypes.byref(corner_pref),
            ctypes.sizeof(corner_pref),
        )
        return True
    except Exception:
        return False


def _vbs_quote(value: Path | str) -> str:
    return '"' + str(value).replace('"', '""') + '"'


def build_shortcut_powershell_script(app_dir: Path, remove_legacy: bool = True) -> str:
    """Формирует UTF-8 PowerShell-скрипт для создания ярлыка «Задачник» с иконкой."""
    remove_block = ""
    if remove_legacy:
        remove_block = (
            "$legacyLnk = Join-Path $desktop 'BitrixSnap.lnk'\n"
            "if (Test-Path -LiteralPath $legacyLnk) {\n"
            "    Remove-Item -LiteralPath $legacyLnk -Force -ErrorAction SilentlyContinue\n"
            "}\n"
        )

    return f"""$ErrorActionPreference = 'Stop'
$appDir = {_ps_quote(app_dir)}
$ws = New-Object -ComObject WScript.Shell
$desktop = [Environment]::GetFolderPath('Desktop')
$lnkPath = Join-Path $desktop '{APP_NAME}.lnk'
$pythonw = Join-Path $appDir '.venv\\Scripts\\pythonw.exe'
$appPy = Join-Path $appDir 'app.py'
$icoPath = Join-Path $appDir 'assets\\zadachnik.ico'

$lnk = $ws.CreateShortcut($lnkPath)
$lnk.TargetPath = $pythonw
$lnk.Arguments = '"' + $appPy + '"'
$lnk.WorkingDirectory = $appDir
$lnk.Description = '{APP_NAME} — скриншоты в задачи Битрикс24'
if (Test-Path -LiteralPath $icoPath) {{
    $lnk.IconLocation = $icoPath + ',0'
}}
$lnk.Save()
{remove_block}"""


def build_shortcut_vbs_script(app_dir: Path, remove_legacy: bool = True) -> str:
    """Формирует VBScript (UTF-16) для создания ярлыка «Задачник» без PowerShell."""
    app_dir_str = str(app_dir).rstrip("\\/")
    remove_block = ""
    if remove_legacy:
        remove_block = (
            'legacyLnk = fso.BuildPath(desktop, "BitrixSnap.lnk")\n'
            "If fso.FileExists(legacyLnk) Then\n"
            "    On Error Resume Next\n"
            "    fso.DeleteFile legacyLnk, True\n"
            "    On Error GoTo 0\n"
            "End If\n"
        )

    return (
        "Option Explicit\n"
        "Dim ws, fso, desktop, appDir, lnkPath, pythonw, appPy, icoPath, lnk, legacyLnk\n"
        'Set ws = CreateObject("WScript.Shell")\n'
        'Set fso = CreateObject("Scripting.FileSystemObject")\n'
        f"appDir = {_vbs_quote(app_dir_str)}\n"
        'desktop = ws.SpecialFolders("Desktop")\n'
        f"lnkPath = fso.BuildPath(desktop, {_vbs_quote(APP_NAME + '.lnk')})\n"
        'pythonw = fso.BuildPath(appDir, ".venv\\Scripts\\pythonw.exe")\n'
        'appPy = fso.BuildPath(appDir, "app.py")\n'
        'icoPath = fso.BuildPath(appDir, "assets\\zadachnik.ico")\n'
        "Set lnk = ws.CreateShortcut(lnkPath)\n"
        "lnk.TargetPath = pythonw\n"
        'lnk.Arguments = """" & appPy & """"\n'
        "lnk.WorkingDirectory = appDir\n"
        f"lnk.Description = {_vbs_quote(APP_NAME + ' — скриншоты в задачи Битрикс24')}\n"
        "If fso.FileExists(icoPath) Then\n"
        '    lnk.IconLocation = icoPath & ",0"\n'
        "End If\n"
        "lnk.Save\n"
        f"{remove_block}"
    )


def create_or_update_desktop_shortcut(app_dir: Path, remove_legacy: bool = True) -> Path:
    """Создаёт или обновляет ярлык «Задачник.lnk» на рабочем столе Windows (PowerShell + VBS fallback)."""
    ps_content = build_shortcut_powershell_script(app_dir, remove_legacy=remove_legacy)
    fd, tmp_name = tempfile.mkstemp(prefix="zadachnik_shortcut_", suffix=".ps1")
    ps_path = Path(tmp_name)
    vbs_path: Optional[Path] = None
    no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig") as handle:
            handle.write(ps_content)
        if os.name == "nt":
            try:
                subprocess.run(
                    [
                        "powershell.exe",
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-WindowStyle",
                        "Hidden",
                        "-File",
                        str(ps_path),
                    ],
                    check=True,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=no_window,
                )
            except Exception:
                vbs_content = build_shortcut_vbs_script(app_dir, remove_legacy=remove_legacy)
                vfd, vtmp_name = tempfile.mkstemp(prefix="zadachnik_shortcut_", suffix=".vbs")
                vbs_path = Path(vtmp_name)
                with os.fdopen(vfd, "w", encoding="utf-16", newline="\r\n") as handle:
                    handle.write(vbs_content)
                subprocess.run(
                    ["cscript.exe", "//Nologo", str(vbs_path)],
                    check=True,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=no_window,
                )
    finally:
        if os.name == "nt":
            for tmp_file in (ps_path, vbs_path):
                if tmp_file is not None:
                    try:
                        tmp_file.unlink(missing_ok=True)
                    except OSError:
                        pass
    return ps_path
