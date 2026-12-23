"""Точка входа «Задачника» для Windows."""

import ctypes
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path


def _get_crash_log_path() -> Path:
    try:
        from bitrix_snap.config import get_config_path

        return get_config_path().parent / "crash.log"
    except Exception:
        if os.name == "nt":
            appdata = os.environ.get("APPDATA", "").strip()
            base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
            return base / "BitrixSnap" / "crash.log"
        return Path.home() / ".config" / "bitrixsnap" / "crash.log"


def _report_startup_crash(exc: BaseException) -> None:
    tb_text = traceback.format_exc()
    log_path = _get_crash_log_path()
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(f"\n[{stamp}] CRASH:\n{tb_text}\n")
    except OSError:
        pass

    if sys.stderr is not None:
        try:
            sys.stderr.write(tb_text + "\n")
            sys.stderr.flush()
        except Exception:
            pass
    elif os.name == "nt":
        try:
            msgbox = ctypes.windll.user32.MessageBoxW
            msgbox.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
            msgbox.restype = ctypes.c_int
            msgbox(
                None,
                f"Не удалось запустить «Задачник»:\n{exc}\n\nПодробный лог:\n{log_path}",
                "Задачник — ошибка запуска",
                0x10,
            )
        except Exception:
            pass


def main() -> int:
    try:
        os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
        from bitrix_snap import APP_ID
        from bitrix_snap.win_integration import set_windows_app_id

        set_windows_app_id(APP_ID)

        from bitrix_snap.ui_app import run

        return run()
    except Exception as exc:
        _report_startup_crash(exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
