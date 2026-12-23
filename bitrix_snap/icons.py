"""Векторные иконки интерфейса и загрузка иконки приложения «Задачник»."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap


def get_icon_asset_path() -> Optional[Path]:
    """Возвращает путь к файлу иконки приложения (zadachnik.ico или zadachnik.png)."""
    assets_dir = Path(__file__).resolve().parent.parent / "assets"
    for name in ("zadachnik.ico", "zadachnik.png"):
        candidate = assets_dir / name
        if candidate.is_file():
            return candidate
    return None


def _draw_fallback_app_icon(size: int = 64) -> QIcon:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    grad = QLinearGradient(0, 0, 0, size)
    grad.setColorAt(0.0, QColor("#0078D4"))
    grad.setColorAt(1.0, QColor("#005A9E"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(grad)
    r = size * 0.22
    painter.drawRoundedRect(QRectF(2, 2, size - 4, size - 4), r, r)

    painter.setBrush(QColor("#60CDFF"))
    painter.drawEllipse(QRectF(size * 0.62, size * 0.14, size * 0.22, size * 0.22))

    pen = QPen(QColor("#FFFFFF"))
    pen.setWidthF(max(2.0, size * 0.068))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(QRectF(size * 0.22, size * 0.26, size * 0.56, size * 0.52), 7, 7)

    path = QPainterPath()
    path.moveTo(QPointF(size * 0.35, size * 0.53))
    path.lineTo(QPointF(size * 0.46, size * 0.64))
    path.lineTo(QPointF(size * 0.66, size * 0.42))
    painter.drawPath(path)

    painter.end()
    return QIcon(pixmap)


def load_app_icon() -> QIcon:
    """Загружает фирменную иконку «Задачника» из assets/ либо рисует её программно."""
    asset = get_icon_asset_path()
    if asset is not None:
        icon = QIcon(str(asset))
        if not icon.isNull():
            return icon
    return _draw_fallback_app_icon(64)


def make_ui_icon(name: str, color: str, size: int = 16) -> QIcon:
    """Рисует чёткую векторную иконку интерфейса под текущий цвет темы."""
    scale = 2  # HiDPI supersampling
    px = size * scale
    pixmap = QPixmap(px, px)
    pixmap.fill(Qt.GlobalColor.transparent)

    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(px / 24.0, px / 24.0)

    c = QColor(color)
    pen = QPen(c)
    pen.setWidthF(1.9)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    if name == "clipboard":
        p.drawRoundedRect(QRectF(5.5, 5.5, 13, 15.5), 2.2, 2.2)
        p.drawRoundedRect(QRectF(9, 3, 6, 4), 1.3, 1.3)
        p.drawLine(QPointF(9, 11.5), QPointF(15, 11.5))
        p.drawLine(QPointF(9, 15.5), QPointF(13.5, 15.5))
    elif name == "folder":
        path = QPainterPath()
        path.moveTo(QPointF(3, 7.5))
        path.lineTo(QPointF(3, 18.5))
        path.lineTo(QPointF(21, 18.5))
        path.lineTo(QPointF(21, 8.5))
        path.lineTo(QPointF(12, 8.5))
        path.lineTo(QPointF(10, 5.5))
        path.lineTo(QPointF(4.8, 5.5))
        path.closeSubpath()
        p.drawPath(path)
    elif name == "send":
        path = QPainterPath()
        path.moveTo(QPointF(21, 3.5))
        path.lineTo(QPointF(3, 10.8))
        path.lineTo(QPointF(10.5, 13.5))
        path.lineTo(QPointF(13.2, 21))
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(21, 3.5), QPointF(10.5, 13.5))
    elif name == "pin":
        p.drawLine(QPointF(9, 4), QPointF(15, 4))
        p.drawLine(QPointF(10, 4), QPointF(9, 11))
        p.drawLine(QPointF(14, 4), QPointF(15, 11))
        p.drawLine(QPointF(6.5, 12.5), QPointF(17.5, 12.5))
        p.drawLine(QPointF(9, 11), QPointF(6.5, 12.5))
        p.drawLine(QPointF(15, 11), QPointF(17.5, 12.5))
        p.drawLine(QPointF(12, 12.5), QPointF(12, 20.5))
    elif name == "settings":
        p.drawEllipse(QRectF(8.6, 8.6, 6.8, 6.8))
        p.drawEllipse(QRectF(4.5, 4.5, 15, 15))
        for pt in (
            (12, 2.2, 12, 4.5),
            (12, 19.5, 12, 21.8),
            (2.2, 12, 4.5, 12),
            (19.5, 12, 21.8, 12),
            (5.1, 5.1, 6.8, 6.8),
            (17.2, 17.2, 18.9, 18.9),
            (5.1, 18.9, 6.8, 17.2),
            (17.2, 6.8, 18.9, 5.1),
        ):
            p.drawLine(QPointF(pt[0], pt[1]), QPointF(pt[2], pt[3]))
    elif name == "update":
        p.drawLine(QPointF(12, 4), QPointF(12, 15))
        p.drawLine(QPointF(7.5, 10.5), QPointF(12, 15))
        p.drawLine(QPointF(16.5, 10.5), QPointF(12, 15))
        p.drawLine(QPointF(4.5, 19.5), QPointF(19.5, 19.5))
    elif name == "external":
        path = QPainterPath()
        path.moveTo(QPointF(10.5, 6))
        path.lineTo(QPointF(5.5, 6))
        path.lineTo(QPointF(5.5, 18.5))
        path.lineTo(QPointF(18, 18.5))
        path.lineTo(QPointF(18, 13.5))
        p.drawPath(path)
        p.drawLine(QPointF(13.5, 5), QPointF(19, 5))
        p.drawLine(QPointF(19, 5), QPointF(19, 10.5))
        p.drawLine(QPointF(19, 5), QPointF(11.5, 12.5))
    elif name == "clear":
        p.drawLine(QPointF(6.5, 6.5), QPointF(17.5, 17.5))
        p.drawLine(QPointF(17.5, 6.5), QPointF(6.5, 17.5))
    elif name == "camera":
        p.drawRoundedRect(QRectF(3, 6.8, 18, 12.2), 2.5, 2.5)
        path = QPainterPath()
        path.moveTo(QPointF(8, 6.8))
        path.lineTo(QPointF(9.5, 4.3))
        path.lineTo(QPointF(14.5, 4.3))
        path.lineTo(QPointF(16, 6.8))
        p.drawPath(path)
        p.drawEllipse(QRectF(8.6, 9.5, 6.8, 6.8))
    elif name == "webhook":
        p.drawEllipse(QRectF(9, 3.5, 6, 6))
        p.drawEllipse(QRectF(3.5, 14.5, 6, 6))
        p.drawEllipse(QRectF(14.5, 14.5, 6, 6))
        p.drawLine(QPointF(10.5, 9), QPointF(7.8, 15))
        p.drawLine(QPointF(13.5, 9), QPointF(16.2, 15))
        p.drawLine(QPointF(9.5, 17.5), QPointF(14.5, 17.5))
    elif name == "sparkle":
        path = QPainterPath()
        path.moveTo(QPointF(12, 2.8))
        path.lineTo(QPointF(14.4, 9.6))
        path.lineTo(QPointF(21.2, 12))
        path.lineTo(QPointF(14.4, 14.4))
        path.lineTo(QPointF(12, 21.2))
        path.lineTo(QPointF(9.6, 14.4))
        path.lineTo(QPointF(2.8, 12))
        path.lineTo(QPointF(9.6, 9.6))
        path.closeSubpath()
        p.drawPath(path)
    elif name == "mail":
        p.drawRoundedRect(QRectF(3, 5.5, 18, 13), 2.2, 2.2)
        p.drawLine(QPointF(3.8, 6.8), QPointF(12, 13.2))
        p.drawLine(QPointF(20.2, 6.8), QPointF(12, 13.2))
    elif name == "check":
        p.drawLine(QPointF(4.8, 12.6), QPointF(9.8, 17.4))
        p.drawLine(QPointF(9.8, 17.4), QPointF(19.4, 7.2))
    elif name == "refresh":
        p.drawArc(QRectF(4.2, 4.2, 15.6, 15.6), 35 * 16, 290 * 16)
        p.drawLine(QPointF(16.8, 4.6), QPointF(19.5, 8.2))
        p.drawLine(QPointF(19.5, 8.2), QPointF(15.2, 8.6))
    elif name == "eye":
        path = QPainterPath()
        path.moveTo(QPointF(2.5, 12))
        path.quadTo(QPointF(12, 4.2), QPointF(21.5, 12))
        path.quadTo(QPointF(12, 19.8), QPointF(2.5, 12))
        p.drawPath(path)
        p.drawEllipse(QRectF(9.2, 9.2, 5.6, 5.6))
    elif name == "eye_off":
        path = QPainterPath()
        path.moveTo(QPointF(2.5, 12))
        path.quadTo(QPointF(12, 4.2), QPointF(21.5, 12))
        path.quadTo(QPointF(12, 19.8), QPointF(2.5, 12))
        p.drawPath(path)
        p.drawEllipse(QRectF(9.2, 9.2, 5.6, 5.6))
        p.drawLine(QPointF(4, 20), QPointF(20, 4))
    elif name == "warning":
        path = QPainterPath()
        path.moveTo(QPointF(12, 3.8))
        path.lineTo(QPointF(21, 19.6))
        path.lineTo(QPointF(3, 19.6))
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(12, 9.5), QPointF(12, 14.3))
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(10.9, 16.0, 2.2, 2.2))
    elif name == "shortcut":
        p.drawRoundedRect(QRectF(4, 4, 16, 16), 3, 3)
        p.drawLine(QPointF(8.5, 15.5), QPointF(15.5, 8.5))
        p.drawLine(QPointF(10.5, 8.5), QPointF(15.5, 8.5))
        p.drawLine(QPointF(15.5, 8.5), QPointF(15.5, 13.5))
    elif name == "quit":
        path = QPainterPath()
        path.moveTo(QPointF(10, 4.5))
        path.lineTo(QPointF(5, 4.5))
        path.lineTo(QPointF(5, 19.5))
        path.lineTo(QPointF(10, 19.5))
        p.drawPath(path)
        p.drawLine(QPointF(10, 12), QPointF(20, 12))
        p.drawLine(QPointF(16, 8), QPointF(20, 12))
        p.drawLine(QPointF(16, 16), QPointF(20, 12))
    elif name == "open_window":
        p.drawRoundedRect(QRectF(3.5, 4.5, 17, 15), 2.5, 2.5)
        p.drawLine(QPointF(3.5, 9), QPointF(20.5, 9))
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(6, 6.2, 1.5, 1.5))
        p.drawEllipse(QRectF(8.8, 6.2, 1.5, 1.5))
    elif name == "list":
        for y in (7, 12, 17):
            p.drawLine(QPointF(8.5, y), QPointF(20, y))
            p.setBrush(c)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QRectF(4.2, y - 1.1, 2.2, 2.2))
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
    elif name == "theme":
        p.drawEllipse(QRectF(4, 4, 16, 16))
        path = QPainterPath()
        path.moveTo(QPointF(12, 4))
        path.arcTo(QRectF(4, 4, 16, 16), 90, 180)
        path.closeSubpath()
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPath(path)
    else:
        p.drawEllipse(QRectF(5, 5, 14, 14))

    p.end()
    pixmap.setDevicePixelRatio(scale)
    return QIcon(pixmap)
