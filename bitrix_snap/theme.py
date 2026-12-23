"""Тема оформления «Задачника» в стиле Windows 11 Fluent (Light / Dark / System)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Optional

from .win_integration import detect_windows_dark_mode

ThemeMode = Literal["system", "light", "dark"]


@dataclass(frozen=True)
class ThemePalette:
    """Цветовая палитра WinUI 3 / Windows 11."""

    is_dark: bool
    bg: str
    card_bg: str
    card_border: str
    surface_alt: str
    surface_hover: str
    surface_pressed: str
    input_bg: str
    input_border: str
    input_border_focus: str
    text: str
    text_secondary: str
    text_muted: str
    accent: str
    accent_hover: str
    accent_pressed: str
    accent_disabled: str
    accent_text: str
    accent_soft_bg: str
    accent_soft_border: str
    accent_soft_text: str
    success: str
    success_soft_bg: str
    success_soft_border: str
    success_btn_bg: str
    success_btn_hover: str
    warn_text: str
    warn_soft_bg: str
    warn_soft_border: str
    danger: str
    danger_soft_bg: str
    danger_soft_border: str
    divider: str
    scrollbar_thumb: str
    scrollbar_thumb_hover: str
    selection_bg: str
    selection_text: str
    menu_bg: str
    menu_border: str
    tooltip_bg: str
    tooltip_text: str


LIGHT_PALETTE = ThemePalette(
    is_dark=False,
    bg="#F3F3F3",
    card_bg="#FFFFFF",
    card_border="#E5E5E5",
    surface_alt="#F9F9F9",
    surface_hover="#F0F0F0",
    surface_pressed="#E6E6E6",
    input_bg="#FFFFFF",
    input_border="#D1D1D1",
    input_border_focus="#0067C0",
    text="#1A1A1A",
    text_secondary="#5C5C5C",
    text_muted="#7A7A7A",
    accent="#0067C0",
    accent_hover="#005A9E",
    accent_pressed="#004578",
    accent_disabled="#A6C8E6",
    accent_text="#FFFFFF",
    accent_soft_bg="#EBF4FC",
    accent_soft_border="#B9DAFA",
    accent_soft_text="#005A9E",
    success="#0F7B45",
    success_soft_bg="#E6F5EE",
    success_soft_border="#B2DFC8",
    success_btn_bg="#0F7B45",
    success_btn_hover="#0C6438",
    warn_text="#9A5300",
    warn_soft_bg="#FFF4E5",
    warn_soft_border="#F5CFA0",
    danger="#C42B1C",
    danger_soft_bg="#FDECEA",
    danger_soft_border="#F1B7B1",
    divider="#E5E5E5",
    scrollbar_thumb="#C7C7C7",
    scrollbar_thumb_hover="#A0A0A0",
    selection_bg="#CCE4F7",
    selection_text="#1A1A1A",
    menu_bg="#FFFFFF",
    menu_border="#DCDCDC",
    tooltip_bg="#FFFFFF",
    tooltip_text="#1A1A1A",
)

DARK_PALETTE = ThemePalette(
    is_dark=True,
    bg="#202020",
    card_bg="#2B2B2B",
    card_border="#3B3B3B",
    surface_alt="#262626",
    surface_hover="#353535",
    surface_pressed="#3F3F3F",
    input_bg="#323232",
    input_border="#484848",
    input_border_focus="#60CDFF",
    text="#FFFFFF",
    text_secondary="#C5C5C5",
    text_muted="#9A9A9A",
    accent="#0078D4",
    accent_hover="#1A86D9",
    accent_pressed="#0066B5",
    accent_disabled="#3A556E",
    accent_text="#FFFFFF",
    accent_soft_bg="#1F3A52",
    accent_soft_border="#2E5B80",
    accent_soft_text="#60CDFF",
    success="#6CCB5F",
    success_soft_bg="#1E3824",
    success_soft_border="#2F5938",
    success_btn_bg="#167C46",
    success_btn_hover="#1C9354",
    warn_text="#FCE100",
    warn_soft_bg="#3F3618",
    warn_soft_border="#685923",
    danger="#FF99A4",
    danger_soft_bg="#442726",
    danger_soft_border="#6E3B39",
    divider="#3A3A3A",
    scrollbar_thumb="#5A5A5A",
    scrollbar_thumb_hover="#767676",
    selection_bg="#005A9E",
    selection_text="#FFFFFF",
    menu_bg="#2C2C2C",
    menu_border="#454545",
    tooltip_bg="#2C2C2C",
    tooltip_text="#FFFFFF",
)


def resolve_is_dark(
    theme_mode: ThemeMode,
    qt_dark: Optional[bool] = None,
) -> bool:
    """Определяет, нужно ли использовать тёмную тему."""
    if theme_mode == "dark":
        return True
    if theme_mode == "light":
        return False
    if qt_dark is not None:
        return bool(qt_dark)
    reg_dark = detect_windows_dark_mode()
    if reg_dark is not None:
        return reg_dark
    return False


def get_palette(is_dark: bool) -> ThemePalette:
    """Возвращает палитру для светлой или тёмной темы Windows 11."""
    return DARK_PALETTE if is_dark else LIGHT_PALETTE


def build_stylesheet(p: ThemePalette) -> str:
    """Генерирует полный QSS-стиль Windows 11 Fluent без артефактов и чёрных углов."""
    return f"""
QWidget {{
    font-family: "Segoe UI Variable Text", "Segoe UI", "Inter", "Arial", sans-serif;
    font-size: 13px;
    color: {p.text};
}}
QMainWindow, QDialog, QMessageBox {{
    background-color: {p.bg};
}}
QLabel {{
    background-color: transparent;
    color: {p.text};
}}
QToolTip {{
    background-color: {p.tooltip_bg};
    color: {p.tooltip_text};
    border: 1px solid {p.menu_border};
    border-radius: 6px;
    padding: 5px 8px;
}}
#headerTitle {{
    font-size: 17px;
    font-weight: 700;
    color: {p.text};
}}
#versionPill {{
    background-color: {p.surface_hover};
    color: {p.text_secondary};
    border: 1px solid {p.card_border};
    border-radius: 8px;
    padding: 2px 7px;
    font-size: 11px;
    font-weight: 500;
}}
#sectionTitle {{
    font-size: 13px;
    font-weight: 600;
    color: {p.text};
}}
#countBadge {{
    background-color: {p.surface_hover};
    color: {p.text_secondary};
    border: 1px solid {p.card_border};
    border-radius: 9px;
    padding: 1px 7px;
    font-size: 11px;
    font-weight: 600;
}}
#modeBadgeOk {{
    background-color: {p.accent_soft_bg};
    color: {p.accent_soft_text};
    border: 1px solid {p.accent_soft_border};
    border-radius: 11px;
    padding: 4px 10px;
    font-size: 11px;
    font-weight: 600;
}}
#modeBadgeOk:hover {{
    border-color: {p.accent};
}}
#modeBadgeEmail {{
    background-color: {p.success_soft_bg};
    color: {p.success};
    border: 1px solid {p.success_soft_border};
    border-radius: 11px;
    padding: 4px 10px;
    font-size: 11px;
    font-weight: 600;
}}
#modeBadgeEmail:hover {{
    border-color: {p.success};
}}
#modeBadgeWarn {{
    background-color: {p.warn_soft_bg};
    color: {p.warn_text};
    border: 1px solid {p.warn_soft_border};
    border-radius: 11px;
    padding: 4px 10px;
    font-size: 11px;
    font-weight: 600;
}}
#modeBadgeWarn:hover {{
    border-color: {p.warn_text};
}}
#updateBtn {{
    background-color: {p.success_btn_bg};
    color: #FFFFFF;
    border: none;
    border-radius: 11px;
    padding: 4px 11px;
    font-size: 11px;
    font-weight: 600;
}}
#updateBtn:hover {{
    background-color: {p.success_btn_hover};
}}
#updateBtn:disabled {{
    background-color: {p.accent_disabled};
    color: {p.text_muted if p.is_dark else "#F4F7FA"};
}}
QFrame#panelCard {{
    background-color: {p.card_bg};
    border: 1px solid {p.card_border};
    border-radius: 12px;
}}
QFrame#dropZone {{
    background-color: {p.surface_alt};
    border: 2px dashed {p.input_border};
    border-radius: 10px;
}}
QFrame#dropZone[dragActive="true"] {{
    background-color: {p.accent_soft_bg};
    border: 2px dashed {p.accent};
}}
QFrame#dropZone[hasImage="true"] {{
    background-color: {p.surface_alt};
    border: 1px solid {p.card_border};
}}
QFrame#recentCard {{
    background-color: {p.surface_alt};
    border: 1px solid {p.card_border};
    border-radius: 9px;
}}
QFrame#recentCard:hover {{
    border-color: {p.input_border};
}}
QScrollArea#recentScroll,
QWidget#recentViewport,
QWidget#recentContainer {{
    background-color: transparent;
    border: none;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 2px 0 2px 0;
}}
QScrollBar::handle:vertical {{
    background: {p.scrollbar_thumb};
    min-height: 28px;
    border-radius: 4px;
}}
QScrollBar::handle:vertical:hover {{
    background: {p.scrollbar_thumb_hover};
}}
QScrollBar::add-line:vertical,
QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical,
QScrollBar::sub-page:vertical {{
    background: transparent;
    height: 0px;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 8px;
    margin: 0 2px 0 2px;
}}
QScrollBar::handle:horizontal {{
    background: {p.scrollbar_thumb};
    min-width: 28px;
    border-radius: 4px;
}}
QScrollBar::add-line:horizontal,
QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal,
QScrollBar::sub-page:horizontal {{
    background: transparent;
    width: 0px;
}}
QToolButton#iconBtn {{
    background-color: {p.card_bg};
    border: 1px solid {p.card_border};
    border-radius: 8px;
    padding: 5px 7px;
    min-width: 30px;
    min-height: 28px;
    color: {p.text};
}}
QToolButton#iconBtn:hover {{
    background-color: {p.surface_hover};
    border-color: {p.input_border};
}}
QToolButton#iconBtn:pressed {{
    background-color: {p.surface_pressed};
}}
QToolButton#iconBtn:checked {{
    background-color: {p.accent_soft_bg};
    border-color: {p.accent};
    color: {p.accent_soft_text};
}}
QToolButton#clearImgBtn {{
    background-color: {p.surface_hover};
    border: 1px solid {p.card_border};
    border-radius: 12px;
    min-width: 24px;
    min-height: 24px;
    padding: 2px;
}}
QToolButton#clearImgBtn:hover {{
    background-color: {p.danger_soft_bg};
    border-color: {p.danger_soft_border};
}}
QPushButton#primaryBtn {{
    background-color: {p.accent};
    color: {p.accent_text};
    border: none;
    border-radius: 8px;
    padding: 10px 16px;
    font-weight: 600;
    font-size: 13px;
}}
QPushButton#primaryBtn:hover {{
    background-color: {p.accent_hover};
}}
QPushButton#primaryBtn:pressed {{
    background-color: {p.accent_pressed};
}}
QPushButton#primaryBtn:disabled {{
    background-color: {p.accent_disabled};
    color: {p.text_muted if p.is_dark else "#F4F7FA"};
}}
QPushButton#secondaryBtn {{
    background-color: {p.card_bg};
    color: {p.text};
    border: 1px solid {p.input_border};
    border-radius: 8px;
    padding: 6px 12px;
    font-weight: 500;
}}
QPushButton#secondaryBtn:hover {{
    background-color: {p.surface_hover};
    border-color: {p.scrollbar_thumb_hover};
}}
QPushButton#secondaryBtn:pressed {{
    background-color: {p.surface_pressed};
}}
QPushButton#secondaryBtn:disabled {{
    color: {p.text_muted};
    background-color: {p.surface_alt};
}}
QPushButton#headerActionBtn {{
    background-color: {p.card_bg};
    color: {p.text};
    border: 1px solid {p.card_border};
    border-radius: 8px;
    padding: 5px 10px;
    font-size: 12px;
    font-weight: 500;
}}
QPushButton#headerActionBtn:hover {{
    background-color: {p.surface_hover};
    border-color: {p.input_border};
}}
QPushButton#headerActionBtn:checked {{
    background-color: {p.accent_soft_bg};
    border-color: {p.accent};
    color: {p.accent_soft_text};
}}
QLineEdit, QPlainTextEdit, QComboBox, QSpinBox {{
    background-color: {p.input_bg};
    color: {p.text};
    border: 1px solid {p.input_border};
    border-radius: 7px;
    padding: 6px 9px;
    selection-background-color: {p.selection_bg};
    selection-color: {p.selection_text};
}}
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus {{
    border: 1px solid {p.input_border_focus};
}}
QComboBox::drop-down {{
    border: none;
    width: 24px;
}}
QComboBox QAbstractItemView {{
    background-color: {p.menu_bg};
    color: {p.text};
    border: 1px solid {p.menu_border};
    border-radius: 8px;
    padding: 4px;
    selection-background-color: {p.accent_soft_bg};
    selection-color: {p.text};
    outline: 0;
}}
QCheckBox, QRadioButton {{
    color: {p.text};
    spacing: 7px;
    background-color: transparent;
}}
QCheckBox::indicator, QRadioButton::indicator {{
    width: 16px;
    height: 16px;
}}
QProgressBar {{
    background-color: {p.surface_hover};
    border: none;
    border-radius: 3px;
    max-height: 5px;
    min-height: 5px;
}}
QProgressBar::chunk {{
    background-color: {p.accent};
    border-radius: 3px;
}}
QTabWidget::pane {{
    background-color: {p.card_bg};
    border: 1px solid {p.card_border};
    border-radius: 10px;
    margin-top: 8px;
    padding: 8px;
}}
QTabWidget::tab-bar {{
    left: 0px;
}}
QTabBar {{
    background-color: transparent;
}}
QTabBar::tab {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 7px 14px;
    margin-right: 4px;
    color: {p.text_secondary};
    font-weight: 500;
}}
QTabBar::tab:hover {{
    background-color: {p.surface_hover};
    border-color: {p.card_border};
    color: {p.text};
}}
QTabBar::tab:selected {{
    background-color: {p.accent_soft_bg};
    border: 1px solid {p.accent_soft_border};
    color: {p.accent_soft_text};
    font-weight: 600;
}}
QMenu {{
    background-color: {p.menu_bg};
    color: {p.text};
    border: 1px solid {p.menu_border};
    border-radius: 8px;
    padding: 4px;
}}
QMenu::item {{
    padding: 6px 20px 6px 10px;
    border-radius: 5px;
}}
QMenu::item:selected {{
    background-color: {p.accent_soft_bg};
    color: {p.text};
}}
QMenu::separator {{
    height: 1px;
    background-color: {p.divider};
    margin: 4px 8px;
}}
"""
