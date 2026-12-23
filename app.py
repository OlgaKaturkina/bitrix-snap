"""Точка входа BitrixSnap для Windows."""

import os
import sys


def main() -> int:
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
    from bitrix_snap.ui_app import run

    return run()


if __name__ == "__main__":
    raise SystemExit(main())
