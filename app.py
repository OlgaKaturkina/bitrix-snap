"""Точка входа «Задачника» для Windows."""

import os


def main() -> int:
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
    from bitrix_snap import APP_ID
    from bitrix_snap.win_integration import set_windows_app_id

    set_windows_app_id(APP_ID)

    from bitrix_snap.ui_app import run

    return run()


if __name__ == "__main__":
    raise SystemExit(main())
