"""Автообновление «Задачника» через релизы GitHub (чистый Python-установщик без PowerShell)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import requests

from . import APP_NAME, __version__
from .config import AppConfig, get_config_path, load_config

PROTECTED_TOP_LEVEL = {".venv", ".git", "__pycache__", ".pytest_cache", "config.json"}
VERSION_NUM_RE = re.compile(r"\d+")


class UpdateError(Exception):
    """Ошибка проверки или установки обновления с понятным сообщением."""


@dataclass(frozen=True)
class UpdateInfo:
    """Информация о последнем релизе на GitHub."""

    current_version: str
    latest_version: str
    has_update: bool
    release_name: str
    release_notes: str
    html_url: str
    download_url: str
    is_asset_api: bool
    asset_name: str
    published_at: str


@dataclass(frozen=True)
class StagedUpdate:
    """Скачанное и распакованное обновление, готовое к применению."""

    staging_dir: Path
    source_root: Path
    requirements_changed: bool
    version: str


def parse_version(version_str: str) -> tuple[int, ...]:
    """Преобразует строку версии ('v1.2.10') в кортеж чисел (1, 2, 10)."""
    cleaned = (version_str or "").strip().lstrip("vV")
    nums = [int(part) for part in VERSION_NUM_RE.findall(cleaned)]
    return tuple(nums) if nums else (0,)


def is_newer_version(latest: str, current: str) -> bool:
    """Возвращает True, если версия latest строго новее current."""
    a = list(parse_version(latest))
    b = list(parse_version(current))
    max_len = max(len(a), len(b))
    a.extend([0] * (max_len - len(a)))
    b.extend([0] * (max_len - len(b)))
    return tuple(a) > tuple(b)


def get_app_dir() -> Path:
    """Возвращает корневую папку установки «Задачника»."""
    return Path(__file__).resolve().parent.parent


def get_update_log_path() -> Path:
    """Возвращает путь к журналу автообновления (%APPDATA%\\BitrixSnap\\update.log)."""
    return get_config_path().parent / "update.log"


def _append_log(log_path: Path, message: str) -> None:
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(f"[{stamp}] {message}\n")
    except OSError:
        pass


def _github_headers(token: str, current_version: str, accept: str = "application/vnd.github+json") -> dict[str, str]:
    headers = {
        "Accept": accept,
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": f"Zadachnik/{current_version}",
    }
    clean_token = (token or "").strip()
    if clean_token:
        headers["Authorization"] = f"Bearer {clean_token}"
    return headers


def _extract_error_detail(response: requests.Response) -> str:
    try:
        payload = response.json()
        if isinstance(payload, dict):
            return str(payload.get("message") or "")
    except ValueError:
        return (getattr(response, "text", "") or "")[:200]
    return ""


def _translate_github_error(status_code: int, has_token: bool, repo: str, detail: str = "") -> str:
    if status_code == 401:
        return (
            "GitHub отклонил токен (401). Для публичного репозитория оставьте поле токена пустым "
            "либо обновите read-only токен на вкладке «Обновления»."
        )
    if status_code == 403:
        lower = (detail or "").lower()
        if "rate limit" in lower:
            return "Превышен лимит запросов к GitHub API (403). Укажите токен или повторите позже."
        return (
            "Недостаточно прав GitHub-токена (403). Выдайте право Contents: Read-only "
            f"для репозитория {repo}."
        )
    if status_code == 404:
        if not has_token:
            return (
                f"Репозиторий {repo} или опубликованный релиз не найден (404). "
                "Если репозиторий приватный, укажите read-only токен на вкладке «Обновления»."
            )
        return (
            f"Не найден опубликованный релиз в {repo} (404). "
            "Проверьте название репозитория и доступ токена (Contents: Read-only)."
        )
    return f"Ошибка GitHub API (HTTP {status_code}): {detail or 'неизвестная ошибка'}."


def _select_download_target(release: dict) -> tuple[str, bool, str]:
    assets = release.get("assets") or []
    preferred: Optional[dict] = None
    fallback_zip: Optional[dict] = None

    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        url = str(asset.get("url") or "")
        if not name.lower().endswith(".zip") or not url:
            continue
        if name.lower().startswith("bitrix-snap-windows"):
            preferred = asset
            break
        if fallback_zip is None:
            fallback_zip = asset

    chosen = preferred or fallback_zip
    if chosen is not None:
        return str(chosen["url"]), True, str(chosen.get("name") or "update.zip")

    zipball_url = str(release.get("zipball_url") or "")
    if zipball_url:
        return zipball_url, False, "source.zip"

    raise UpdateError("В последнем релизе GitHub не найден ZIP-архив для скачивания.")


def check_for_updates(
    config: AppConfig,
    current_version: str = __version__,
    session: Optional[requests.Session] = None,
) -> UpdateInfo:
    """Проверяет наличие нового релиза на GitHub (при 401 повторяет анонимно для публичного репо)."""
    repo = (config.update_repo or "").strip().strip("/")
    if not repo or "/" not in repo:
        raise UpdateError(
            "Некорректное имя репозитория. Укажите формат владелец/репозиторий (например, OlgaKaturkina/bitrix-snap)."
        )

    token = (config.github_token or "").strip()
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    headers = _github_headers(token, current_version)
    http = session or requests.Session()

    try:
        response = http.get(url, headers=headers, timeout=20)
    except requests.RequestException as exc:
        raise UpdateError(f"Ошибка сети при проверке обновлений на GitHub: {exc}") from exc

    if response.status_code == 401 and token:
        orig_detail = _extract_error_detail(response)
        anon_headers = _github_headers("", current_version)
        try:
            retry_resp = http.get(url, headers=anon_headers, timeout=20)
        except requests.RequestException as exc:
            raise UpdateError(f"Ошибка сети при проверке обновлений на GitHub: {exc}") from exc
        if retry_resp.status_code < 400:
            response = retry_resp
        else:
            raise UpdateError(_translate_github_error(401, True, repo, orig_detail))

    if response.status_code >= 400:
        detail = _extract_error_detail(response)
        raise UpdateError(_translate_github_error(response.status_code, bool(token), repo, detail))

    try:
        release = response.json()
    except ValueError as exc:
        raise UpdateError("GitHub вернул некорректный JSON-ответ.") from exc

    if not isinstance(release, dict):
        raise UpdateError("Неожиданный формат ответа GitHub Releases.")

    tag_name = str(release.get("tag_name") or "").strip()
    if not tag_name:
        raise UpdateError("В последнем релизе GitHub отсутствует тег версии.")

    latest_version = tag_name.lstrip("vV")
    download_url, is_asset_api, asset_name = _select_download_target(release)

    return UpdateInfo(
        current_version=current_version,
        latest_version=latest_version,
        has_update=is_newer_version(latest_version, current_version),
        release_name=str(release.get("name") or tag_name),
        release_notes=str(release.get("body") or "").strip(),
        html_url=str(release.get("html_url") or ""),
        download_url=download_url,
        is_asset_api=is_asset_api,
        asset_name=asset_name,
        published_at=str(release.get("published_at") or ""),
    )


def _is_source_root(path: Path) -> bool:
    return (path / "app.py").is_file() and (path / "bitrix_snap" / "__init__.py").is_file()


def find_source_root(extracted_dir: Path) -> Path:
    """Находит каталог с исходниками «Задачника» внутри распакованного архива."""
    if _is_source_root(extracted_dir):
        return extracted_dir

    for child in sorted(extracted_dir.iterdir()):
        if child.is_dir() and _is_source_root(child):
            return child

    for candidate in sorted(extracted_dir.rglob("app.py")):
        parent = candidate.parent
        if _is_source_root(parent):
            return parent

    raise UpdateError("В скачанном архиве не найдены файлы «Задачника» (app.py и bitrix_snap/).")


def _safe_extract_zip(zip_path: Path, target_dir: Path) -> None:
    target_resolved = target_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        corrupt = zf.testzip()
        if corrupt is not None:
            raise UpdateError(f"Скачанный архив повреждён (файл {corrupt}).")

        for member in zf.infolist():
            dest_path = (target_resolved / member.filename).resolve()
            if dest_path != target_resolved and target_resolved not in dest_path.parents:
                raise UpdateError(f"Небезопасный путь в архиве обновления: {member.filename}")
        zf.extractall(target_resolved)


def _requirements_differ(source_root: Path, app_dir: Path) -> bool:
    new_req = source_root / "requirements.txt"
    old_req = app_dir / "requirements.txt"
    if not new_req.is_file():
        return False
    if not old_req.is_file():
        return True
    try:
        new_norm = "\n".join(line.strip() for line in new_req.read_text(encoding="utf-8").splitlines() if line.strip())
        old_norm = "\n".join(line.strip() for line in old_req.read_text(encoding="utf-8").splitlines() if line.strip())
        return new_norm != old_norm
    except OSError:
        return True


def download_and_stage_update(
    info: UpdateInfo,
    config: AppConfig,
    app_dir: Optional[Path] = None,
    on_progress: Optional[Callable[[str], None]] = None,
    session: Optional[requests.Session] = None,
) -> StagedUpdate:
    """Скачивает ZIP обновления во временную папку и проверяет его целостность."""
    target_app_dir = app_dir or get_app_dir()
    token = (config.github_token or "").strip()
    accept = "application/octet-stream" if info.is_asset_api else "application/vnd.github+json"
    headers = _github_headers(token, info.current_version, accept=accept)
    http = session or requests.Session()

    if on_progress:
        on_progress(f"Скачиваю {info.asset_name} (v{info.latest_version})...")

    staging_dir = Path(tempfile.mkdtemp(prefix="bitrixsnap_update_"))
    zip_path = staging_dir / "update.zip"
    extract_dir = staging_dir / "extracted"
    extract_dir.mkdir(parents=True, exist_ok=True)

    try:
        try:
            response = http.get(
                info.download_url,
                headers=headers,
                allow_redirects=True,
                timeout=120,
            )
        except requests.RequestException as exc:
            raise UpdateError(f"Ошибка сети при скачивании обновления: {exc}") from exc

        if response.status_code == 401 and token:
            orig_detail = _extract_error_detail(response)
            anon_headers = _github_headers("", info.current_version, accept=accept)
            try:
                retry_resp = http.get(
                    info.download_url,
                    headers=anon_headers,
                    allow_redirects=True,
                    timeout=120,
                )
            except requests.RequestException as exc:
                raise UpdateError(f"Ошибка сети при скачивании обновления: {exc}") from exc
            if retry_resp.status_code < 400:
                response = retry_resp
            else:
                raise UpdateError(_translate_github_error(401, True, config.update_repo, orig_detail))

        if response.status_code >= 400:
            raise UpdateError(
                _translate_github_error(
                    response.status_code,
                    bool(token),
                    config.update_repo,
                    _extract_error_detail(response),
                )
            )

        zip_path.write_bytes(response.content)

        if on_progress:
            on_progress("Распаковываю и проверяю обновление...")

        try:
            _safe_extract_zip(zip_path, extract_dir)
        except zipfile.BadZipFile as exc:
            raise UpdateError(f"Скачанный файл не является корректным ZIP-архивом: {exc}") from exc

        source_root = find_source_root(extract_dir)
        req_changed = _requirements_differ(source_root, target_app_dir)

        return StagedUpdate(
            staging_dir=staging_dir,
            source_root=source_root,
            requirements_changed=req_changed,
            version=info.latest_version,
        )
    except Exception:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise


def copy_update_files(source_root: Path, app_dir: Path) -> list[str]:
    """Копирует файлы обновления в папку приложения, не затрагивая .venv, .git и config.json."""
    src_resolved = source_root.resolve()
    dst_resolved = app_dir.resolve()
    copied: list[str] = []

    for item in sorted(src_resolved.rglob("*")):
        rel = item.relative_to(src_resolved)
        if not rel.parts:
            continue
        if rel.parts[0] in PROTECTED_TOP_LEVEL:
            continue
        if any(part in ("__pycache__", ".pytest_cache") for part in rel.parts):
            continue
        if item.is_dir():
            continue

        dest = dst_resolved / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, dest)
        copied.append(str(rel).replace("\\", "/"))

    return copied


def _clear_stale_pyc(app_dir: Path) -> None:
    cache_dir = app_dir / "bitrix_snap" / "__pycache__"
    if cache_dir.is_dir():
        for pyc in cache_dir.glob("*.pyc"):
            try:
                pyc.unlink(missing_ok=True)
            except OSError:
                pass


def _ps_quote(value: Path | str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def build_windows_updater_script(
    source_root: Path,
    app_dir: Path,
    pid: int,
    requirements_changed: bool,
    staging_dir: Path,
) -> str:
    """Генерирует устаревший PowerShell-скрипт (оставлен для обратной совместимости)."""
    req_flag = "$true" if requirements_changed else "$false"
    script = f"""$ErrorActionPreference = 'Stop'
$sourceRoot = {_ps_quote(source_root)}
$appDir = {_ps_quote(app_dir)}
$targetPid = {int(pid)}
$updateDeps = {req_flag}
$stagingDir = {_ps_quote(staging_dir)}
$protected = @('.venv', '.git', '__pycache__', '.pytest_cache', 'config.json')

# 1. Ждём закрытия текущего процесса {APP_NAME} (до 20 секунд)
for ($i = 0; $i -lt 40; $i++) {{
    $proc = Get-Process -Id $targetPid -ErrorAction SilentlyContinue
    if (-not $proc) {{ break }}
    Start-Sleep -Milliseconds 500
}}

# 2. Копируем новые файлы, сохраняя .venv, .git и настройки пользователя
$srcPrefix = (Resolve-Path -LiteralPath $sourceRoot).Path.TrimEnd('\\')
Get-ChildItem -LiteralPath $srcPrefix -Recurse -File -Force | ForEach-Object {{
    $rel = $_.FullName.Substring($srcPrefix.Length).TrimStart('\\')
    if (-not $rel) {{ return }}
    $parts = $rel -split '[\\\\/]'
    if ($protected -contains $parts[0]) {{ return }}
    if ($parts -contains '__pycache__' -or $parts -contains '.pytest_cache') {{ return }}
    $dest = Join-Path $appDir $rel
    $destDir = Split-Path -Parent $dest
    if (-not (Test-Path -LiteralPath $destDir)) {{
        New-Item -ItemType Directory -Path $destDir -Force | Out-Null
    }}
    Copy-Item -LiteralPath $_.FullName -Destination $dest -Force
}}

# 3. Если изменился requirements.txt — доустанавливаем зависимости в существующее .venv
$venvPython = Join-Path $appDir '.venv\\Scripts\\python.exe'
$reqFile = Join-Path $appDir 'requirements.txt'
if ($updateDeps -and (Test-Path -LiteralPath $venvPython) -and (Test-Path -LiteralPath $reqFile)) {{
    Write-Host 'Обновляю зависимости «{APP_NAME}»...'
    & $venvPython -m pip install --disable-pip-version-check -r $reqFile
}}

# 4. Обновляем ярлык «{APP_NAME}» с иконкой и удаляем старый BitrixSnap.lnk
try {{
    $ws = New-Object -ComObject WScript.Shell
    $desktop = [Environment]::GetFolderPath('Desktop')
    $lnkPath = Join-Path $desktop '{APP_NAME}.lnk'
    $pythonwLnk = Join-Path $appDir '.venv\\Scripts\\pythonw.exe'
    $appPyLnk = Join-Path $appDir 'app.py'
    $icoPath = Join-Path $appDir 'assets\\zadachnik.ico'
    $lnk = $ws.CreateShortcut($lnkPath)
    $lnk.TargetPath = $pythonwLnk
    $lnk.Arguments = '"' + $appPyLnk + '"'
    $lnk.WorkingDirectory = $appDir
    $lnk.Description = '{APP_NAME} — скриншоты в задачи Битрикс24'
    if (Test-Path -LiteralPath $icoPath) {{
        $lnk.IconLocation = $icoPath + ',0'
    }}
    $lnk.Save()
    $legacyLnk = Join-Path $desktop 'BitrixSnap.lnk'
    if (Test-Path -LiteralPath $legacyLnk) {{
        Remove-Item -LiteralPath $legacyLnk -Force -ErrorAction SilentlyContinue
    }}
}} catch {{
    # Не мешаем перезапуску, если рабочий стол недоступен
}}

# 5. Перезапускаем «{APP_NAME}»
$vbs = Join-Path $appDir 'BitrixSnap.vbs'
$pythonw = Join-Path $appDir '.venv\\Scripts\\pythonw.exe'
$appPy = Join-Path $appDir 'app.py'
if (Test-Path -LiteralPath $vbs) {{
    Start-Process -FilePath 'wscript.exe' -ArgumentList ('"' + $vbs + '"') -WorkingDirectory $appDir
}} elseif (Test-Path -LiteralPath $pythonw) {{
    Start-Process -FilePath $pythonw -ArgumentList ('"' + $appPy + '"') -WorkingDirectory $appDir
}}

# 6. Очищаем временную папку обновления
Start-Sleep -Seconds 2
Remove-Item -LiteralPath $stagingDir -Recurse -Force -ErrorAction SilentlyContinue
"""
    return script


def build_windows_python_updater_script(
    source_root: Path,
    app_dir: Path,
    pid: int,
    requirements_changed: bool,
    staging_dir: Path,
    log_path: Optional[Path] = None,
) -> str:
    """Генерирует автономный Python-скрипт apply_update.py для надёжного обновления на Windows."""
    target_log = log_path or get_update_log_path()
    protected_list = sorted(PROTECTED_TOP_LEVEL)
    constants_block = (
        f"APP_NAME = {json.dumps(APP_NAME, ensure_ascii=False)}\n"
        f"SOURCE_ROOT = Path({json.dumps(str(source_root), ensure_ascii=False)})\n"
        f"APP_DIR = Path({json.dumps(str(app_dir), ensure_ascii=False)})\n"
        f"TARGET_PID = {int(pid)}\n"
        f"UPDATE_DEPS = {bool(requirements_changed)!r}\n"
        f"STAGING_DIR = Path({json.dumps(str(staging_dir), ensure_ascii=False)})\n"
        f"LOG_PATH = Path({json.dumps(str(target_log), ensure_ascii=False)})\n"
        f"PROTECTED_TOP_LEVEL = set({json.dumps(protected_list, ensure_ascii=False)})\n"
    )

    body = r'''
import ctypes
import shutil
import subprocess
import sys
import time
import traceback
from datetime import datetime


def log(msg: str) -> None:
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(f"[{stamp}] {msg}\n")
    except OSError:
        pass


def show_error_box(message: str) -> None:
    if os.name != "nt":
        return
    try:
        msgbox = ctypes.windll.user32.MessageBoxW
        msgbox.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
        msgbox.restype = ctypes.c_int
        msgbox(None, message, f"{APP_NAME} — обновление", 0x10)
    except Exception:
        pass


def wait_for_pid_exit(pid: int, timeout_ms: int = 25000) -> None:
    if pid <= 0 or os.name != "nt":
        return
    SYNCHRONIZE = 0x00100000
    try:
        kernel32 = ctypes.windll.kernel32
        open_proc = kernel32.OpenProcess
        open_proc.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_uint]
        open_proc.restype = ctypes.c_void_p

        wait_single = kernel32.WaitForSingleObject
        wait_single.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        wait_single.restype = ctypes.c_uint

        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [ctypes.c_void_p]
        close_handle.restype = ctypes.c_int

        handle = open_proc(SYNCHRONIZE, False, pid)
        if handle:
            try:
                res = wait_single(handle, timeout_ms)
                log(f"Ожидание завершения PID {pid}: результат={res}")
            finally:
                close_handle(handle)
        else:
            log(f"PID {pid} уже завершён или недоступен для ожидания.")
    except Exception as exc:
        log(f"Не удалось дождаться PID {pid}: {exc}")
    time.sleep(0.5)


def copy_files_with_retry() -> int:
    src_resolved = SOURCE_ROOT.resolve()
    dst_resolved = APP_DIR.resolve()
    copied = 0
    for item in sorted(src_resolved.rglob("*")):
        rel = item.relative_to(src_resolved)
        if not rel.parts:
            continue
        if rel.parts[0] in PROTECTED_TOP_LEVEL:
            continue
        if any(part in ("__pycache__", ".pytest_cache") for part in rel.parts):
            continue
        if item.is_dir():
            continue

        dest = dst_resolved / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        last_exc = None
        for attempt in range(5):
            try:
                shutil.copy2(item, dest)
                last_exc = None
                break
            except (PermissionError, OSError) as exc:
                last_exc = exc
                time.sleep(0.4)
        if last_exc is not None:
            raise last_exc
        copied += 1

    cache_dir = dst_resolved / "bitrix_snap" / "__pycache__"
    if cache_dir.is_dir():
        for pyc in cache_dir.glob("*.pyc"):
            try:
                pyc.unlink(missing_ok=True)
            except OSError:
                pass
    return copied


def install_requirements() -> None:
    venv_python = APP_DIR / ".venv" / "Scripts" / "python.exe"
    req_file = APP_DIR / "requirements.txt"
    if not UPDATE_DEPS or not venv_python.is_file() or not req_file.is_file():
        return
    log("Обновляю зависимости из requirements.txt...")
    res = subprocess.run(
        [str(venv_python), "-m", "pip", "install", "--disable-pip-version-check", "-r", str(req_file)],
        cwd=str(APP_DIR),
        capture_output=True,
        text=True,
    )
    if res.stdout:
        log(f"pip stdout: {res.stdout[-2000:]}")
    if res.stderr:
        log(f"pip stderr: {res.stderr[-2000:]}")
    if res.returncode != 0:
        raise RuntimeError(f"pip install завершился с кодом {res.returncode}")


def refresh_shortcut() -> None:
    try:
        app_dir_str = str(APP_DIR)
        if app_dir_str not in sys.path:
            sys.path.insert(0, app_dir_str)
        from bitrix_snap.win_integration import create_or_update_desktop_shortcut

        create_or_update_desktop_shortcut(APP_DIR, remove_legacy=True)
        log("Ярлык на рабочем столе обновлён.")
    except Exception as exc:
        log(f"Не удалось обновить ярлык (пропускаю): {exc}")


def relaunch_app(verify_startup: bool = True) -> None:
    pythonw = APP_DIR / ".venv" / "Scripts" / "pythonw.exe"
    python_exe = APP_DIR / ".venv" / "Scripts" / "python.exe"
    app_py = APP_DIR / "app.py"
    vbs = APP_DIR / "BitrixSnap.vbs"

    if pythonw.is_file() and app_py.is_file():
        cmd = [str(pythonw), str(app_py)]
    elif Path(sys.executable).is_file() and app_py.is_file():
        cmd = [sys.executable, str(app_py)]
    elif vbs.is_file():
        cmd = ["wscript.exe", str(vbs)]
    else:
        raise FileNotFoundError(f"Не найден файл запуска в {APP_DIR}")

    creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    log(f"Запускаю приложение: {cmd}")
    proc = subprocess.Popen(
        cmd,
        cwd=str(APP_DIR),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=creationflags,
    )

    if verify_startup and os.name == "nt":
        time.sleep(1.5)
        exit_code = proc.poll()
        if exit_code is not None and exit_code != 0:
            log(f"Приложение завершилось сразу после запуска (код {exit_code}). Собираю диагностику...")
            diag_tail = ""
            if python_exe.is_file() and app_py.is_file():
                try:
                    diag = subprocess.run(
                        [str(python_exe), str(app_py)],
                        cwd=str(APP_DIR),
                        capture_output=True,
                        text=True,
                        timeout=5,
                    )
                    diag_tail = ((diag.stderr or "") + "\n" + (diag.stdout or "")).strip()[-1200:]
                except subprocess.TimeoutExpired:
                    diag_tail = "Диагностический запуск не завершился за 5 сек."
                except Exception as exc:
                    diag_tail = f"Ошибка диагностики: {exc}"
            if diag_tail:
                log(f"Диагностика запуска:\n{diag_tail}")
            show_error_box(
                f"Не удалось запустить {APP_NAME} после обновления (код {exit_code}).\n\n"
                f"Подробности записаны в:\n{LOG_PATH}"
            )


def cleanup_staging() -> None:
    for target in (STAGING_DIR / "extracted", STAGING_DIR / "update.zip", STAGING_DIR):
        try:
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
            elif target.exists():
                target.unlink(missing_ok=True)
        except OSError:
            pass


def main() -> int:
    log("=== Старт автообновления ===")
    log(f"source={SOURCE_ROOT}, app={APP_DIR}, pid={TARGET_PID}, update_deps={UPDATE_DEPS}")
    try:
        wait_for_pid_exit(TARGET_PID, 25000)
        copied = copy_files_with_retry()
        log(f"Скопировано файлов: {copied}")
        install_requirements()
        refresh_shortcut()
        relaunch_app(verify_startup=True)
        log("=== Автообновление завершено ===")
        return 0
    except Exception as exc:
        tb = traceback.format_exc()
        log(f"ОШИБКА ОБНОВЛЕНИЯ:\n{tb}")
        show_error_box(
            f"Ошибка при обновлении {APP_NAME}:\n{exc}\n\n"
            f"Подробный лог:\n{LOG_PATH}"
        )
        try:
            relaunch_app(verify_startup=False)
        except Exception as relaunch_exc:
            log(f"Не удалось перезапустить приложение после ошибки: {relaunch_exc}")
        return 1
    finally:
        cleanup_staging()


if __name__ == "__main__":
    raise SystemExit(main())
'''
    return "import os\nfrom pathlib import Path\n\n" + constants_block + body


def launch_windows_updater(
    staged: StagedUpdate,
    app_dir: Optional[Path] = None,
    pid: Optional[int] = None,
) -> Path:
    """Записывает apply_update.py (UTF-8) и запускает его отдельным Python-процессом."""
    target_app_dir = app_dir or get_app_dir()
    target_pid = pid if pid is not None else os.getpid()
    log_path = get_update_log_path()
    script_content = build_windows_python_updater_script(
        source_root=staged.source_root,
        app_dir=target_app_dir,
        pid=target_pid,
        requirements_changed=staged.requirements_changed,
        staging_dir=staged.staging_dir,
        log_path=log_path,
    )

    script_path = staged.staging_dir / "apply_update.py"
    script_path.write_text(script_content, encoding="utf-8")

    exe_name = "python.exe" if staged.requirements_changed else "pythonw.exe"
    venv_exe = target_app_dir / ".venv" / "Scripts" / exe_name
    py_exe = venv_exe if venv_exe.is_file() else Path(sys.executable)

    cmd = [str(py_exe), str(script_path)]
    popen_kwargs: dict = {
        "cwd": str(Path(tempfile.gettempdir())),
        "close_fds": True,
    }
    if os.name == "nt":
        new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        if staged.requirements_changed:
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_CONSOLE", 0) | new_group
        else:
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | new_group
            popen_kwargs["stdin"] = subprocess.DEVNULL
            popen_kwargs["stdout"] = subprocess.DEVNULL
            popen_kwargs["stderr"] = subprocess.DEVNULL
    else:
        popen_kwargs["stdin"] = subprocess.DEVNULL
        popen_kwargs["stdout"] = subprocess.DEVNULL
        popen_kwargs["stderr"] = subprocess.DEVNULL

    subprocess.Popen(cmd, **popen_kwargs)
    return script_path


def run_cli_update(app_dir: Optional[Path] = None, relaunch: bool = True) -> int:
    """Консольное обновление «Задачника» (используется из update.bat)."""
    target_app_dir = app_dir or get_app_dir()
    log_path = get_update_log_path()
    _append_log(log_path, "=== Запуск консольного обновления (update.bat) ===")

    try:
        cfg = load_config()
        print(f"{APP_NAME}: текущая версия v{__version__}")
        print(f"Проверяю последний релиз в {cfg.update_repo}...")
        info = check_for_updates(cfg, current_version=__version__)

        if not info.has_update:
            print(f"У вас уже установлена последняя версия (v{info.current_version}).")
            return 0

        print(f"Найдено обновление: v{info.latest_version}. Скачиваю...")
        staged = download_and_stage_update(
            info,
            cfg,
            app_dir=target_app_dir,
            on_progress=print,
        )
        try:
            copied = copy_update_files(staged.source_root, target_app_dir)
            _clear_stale_pyc(target_app_dir)
            print(f"Обновлено файлов: {len(copied)}")
            _append_log(log_path, f"CLI: обновлено файлов: {len(copied)} (v{staged.version})")

            if staged.requirements_changed:
                venv_python = target_app_dir / ".venv" / "Scripts" / "python.exe"
                py_exe = venv_python if venv_python.is_file() else Path(sys.executable)
                req_file = target_app_dir / "requirements.txt"
                if req_file.is_file():
                    print("Устанавливаю обновлённые зависимости...")
                    res = subprocess.run(
                        [str(py_exe), "-m", "pip", "install", "--disable-pip-version-check", "-r", str(req_file)],
                        cwd=str(target_app_dir),
                    )
                    if res.returncode != 0:
                        raise UpdateError(f"pip install завершился с кодом {res.returncode}")
        finally:
            shutil.rmtree(staged.staging_dir, ignore_errors=True)

        if os.name == "nt":
            try:
                from .win_integration import create_or_update_desktop_shortcut

                create_or_update_desktop_shortcut(target_app_dir, remove_legacy=True)
                print(f"Ярлык «{APP_NAME}» на рабочем столе обновлён.")
            except Exception as exc:
                _append_log(log_path, f"CLI: не удалось обновить ярлык: {exc}")

            if relaunch:
                pythonw = target_app_dir / ".venv" / "Scripts" / "pythonw.exe"
                app_py = target_app_dir / "app.py"
                cmd = [str(pythonw if pythonw.is_file() else sys.executable), str(app_py)]
                print(f"Запускаю {APP_NAME} v{info.latest_version}...")
                subprocess.Popen(
                    cmd,
                    cwd=str(target_app_dir),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                    creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                )

        print(f"Готово! {APP_NAME} обновлён до v{info.latest_version}. Настройки сохранены.")
        return 0
    except Exception as exc:
        _append_log(log_path, f"CLI ОШИБКА: {exc}")
        print(f"[ОШИБКА] {exc}")
        print(f"Лог: {log_path}")
        return 1


if __name__ == "__main__":
    raise SystemExit(run_cli_update())
