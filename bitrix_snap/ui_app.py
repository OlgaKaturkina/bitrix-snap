"""Графический интерфейс «Задачника» на PySide6 в стиле Windows 11 Fluent."""

from __future__ import annotations

import base64
import html
import os
import sys
from pathlib import Path
from typing import Literal, Optional

from PySide6.QtCore import (
    QBuffer,
    QByteArray,
    QIODevice,
    QSize,
    Qt,
    QThread,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QDesktopServices,
    QDragEnterEvent,
    QDropEvent,
    QIcon,
    QImage,
    QKeySequence,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QSystemTrayIcon,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import APP_NAME, DEFAULT_UPDATE_REPO, __version__
from .ai_analyzer import list_openai_models
from .bitrix_webhook import BitrixWebhookClient, ConnectionCheckResult
from .config import (
    GEMINI_MODELS,
    OPENAI_PRESETS,
    THEME_MODES,
    AppConfig,
    load_config,
    save_config,
    validate_ready_for_send,
)
from .email_sender import test_smtp_connection
from .icons import load_app_icon, make_ui_icon
from .image_utils import (
    PreparedImage,
    load_image_file,
    prepare_image_bytes,
    prepare_raw_rgb_image,
)
from .pipeline import TaskResult, process_screenshot_to_task
from .theme import (
    ThemePalette,
    build_stylesheet,
    get_palette,
    resolve_is_dark,
)
from .updater import (
    StagedUpdate,
    UpdateInfo,
    check_for_updates,
    copy_update_files,
    download_and_stage_update,
    get_app_dir,
    launch_windows_updater,
)
from .win_integration import (
    apply_windows_titlebar_theme,
    create_or_update_desktop_shortcut,
)

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
LAYOUT_VERSION = 2


def _qimage_to_png_bytes(qimg: QImage) -> bytes:
    byte_array = QByteArray()
    buffer = QBuffer(byte_array)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    qimg.save(buffer, "PNG")
    buffer.close()
    return bytes(byte_array.data())


def _prepare_qimage_fast(qimg: QImage) -> PreparedImage:
    try:
        rgb = qimg.convertToFormat(QImage.Format.Format_RGB888)
        stride = int(rgb.bytesPerLine())
        height = int(rgb.height())
        width = int(rgb.width())
        raw_bytes = bytes(rgb.constBits())[: stride * height]
        return prepare_raw_rgb_image(raw_bytes, width=width, height=height, stride=stride)
    except Exception:
        return prepare_image_bytes(_qimage_to_png_bytes(qimg))


def _extract_image_from_mimedata(mime_data) -> Optional[PreparedImage]:
    if mime_data is None:
        return None

    if mime_data.hasImage():
        raw_img = mime_data.imageData()
        if isinstance(raw_img, QImage) and not raw_img.isNull():
            return _prepare_qimage_fast(raw_img)
        if isinstance(raw_img, QPixmap) and not raw_img.isNull():
            return _prepare_qimage_fast(raw_img.toImage())

    if mime_data.hasUrls():
        for url in mime_data.urls():
            if not url.isLocalFile():
                continue
            local_path = Path(url.toLocalFile())
            if local_path.is_file() and local_path.suffix.lower() in IMAGE_EXTENSIONS:
                return load_image_file(local_path)

    return None


def _format_size_kb(byte_count: int) -> str:
    kb = byte_count / 1024.0
    if kb >= 1024:
        return f"{kb / 1024.0:.1f} МБ"
    return f"{max(1, round(kb))} КБ"


def _detect_qt_dark() -> Optional[bool]:
    app = QApplication.instance()
    if app is None:
        return None
    hints = app.styleHints()
    if hasattr(hints, "colorScheme") and hasattr(Qt, "ColorScheme"):
        scheme = hints.colorScheme()
        if scheme == Qt.ColorScheme.Dark:
            return True
        if scheme == Qt.ColorScheme.Light:
            return False
    return None


class SendWorker(QThread):
    """Фоновый поток для анализа скриншота и создания задачи в Битрикс24."""

    progress = Signal(str)
    succeeded = Signal(object)  # TaskResult
    failed = Signal(str)

    def __init__(
        self,
        image: PreparedImage,
        config: AppConfig,
        user_comment: str,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._image = image
        self._config = config.model_copy(deep=True)
        self._user_comment = user_comment

    def run(self) -> None:
        try:
            result = process_screenshot_to_task(
                image=self._image,
                config=self._config,
                user_comment=self._user_comment,
                on_progress=self.progress.emit,
            )
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self.succeeded.emit(result)


class WebhookCheckWorker(QThread):
    """Фоновая проверка входящего вебхука Битрикс24."""

    finished_check = Signal(object)  # ConnectionCheckResult
    failed = Signal(str)

    def __init__(self, webhook_url: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._webhook_url = webhook_url

    def run(self) -> None:
        try:
            client = BitrixWebhookClient(self._webhook_url)
            res = client.test_connection()
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self.finished_check.emit(res)


class ProjectsLoadWorker(QThread):
    """Фоновая загрузка доступных проектов и групп пользователя."""

    loaded = Signal(list)  # list[tuple[int, str]]
    failed = Signal(str)

    def __init__(self, webhook_url: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._webhook_url = webhook_url

    def run(self) -> None:
        try:
            client = BitrixWebhookClient(self._webhook_url)
            projects = client.list_user_projects()
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self.loaded.emit(projects)


class ActiveTasksWarmupWorker(QThread):
    """Тихий фоновый прогрев кэша открытых задач Битрикс24."""

    def __init__(
        self,
        webhook_url: str,
        limit: int = 40,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._webhook_url = webhook_url
        self._limit = limit

    def run(self) -> None:
        try:
            client = BitrixWebhookClient(self._webhook_url)
            client.list_active_tasks(limit=self._limit)
        except Exception:
            pass


class SmtpCheckWorker(QThread):
    """Фоновая проверка SMTP-подключения Gmail."""

    succeeded = Signal(str)
    failed = Signal(str)

    def __init__(self, config: AppConfig, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._config = config.model_copy(deep=True)

    def run(self) -> None:
        try:
            msg = test_smtp_connection(self._config)
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self.succeeded.emit(msg)


class OpenAIModelsWorker(QThread):
    """Фоновая загрузка списка моделей OpenAI-совместимого API."""

    loaded = Signal(list)  # list[str]
    failed = Signal(str)

    def __init__(
        self,
        base_url: str,
        api_key: str,
        proxy: str,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._base_url = base_url
        self._api_key = api_key
        self._proxy = proxy

    def run(self) -> None:
        try:
            models = list_openai_models(self._base_url, self._api_key, self._proxy)
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self.loaded.emit(models)


class UpdateCheckWorker(QThread):
    """Фоновая проверка релизов на GitHub."""

    checked = Signal(object)  # UpdateInfo
    failed = Signal(str)

    def __init__(self, config: AppConfig, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._config = config.model_copy(deep=True)

    def run(self) -> None:
        try:
            info = check_for_updates(self._config)
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self.checked.emit(info)


class UpdateDownloadWorker(QThread):
    """Фоновое скачивание и распаковка архива обновления."""

    progress = Signal(str)
    staged = Signal(object)  # StagedUpdate
    failed = Signal(str)

    def __init__(
        self,
        info: UpdateInfo,
        config: AppConfig,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._info = info
        self._config = config.model_copy(deep=True)

    def run(self) -> None:
        try:
            result = download_and_stage_update(
                self._info,
                self._config,
                on_progress=self.progress.emit,
            )
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self.staged.emit(result)


class CommentEdit(QPlainTextEdit):
    """Поле комментария: Ctrl+Enter отправляет, Ctrl+V с картинкой загружает скриншот."""

    send_requested = Signal()
    image_pasted = Signal(object)  # PreparedImage
    image_error = Signal(str)

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        if (
            event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and event.modifiers() & Qt.KeyboardModifier.ControlModifier
        ):
            self.send_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def insertFromMimeData(self, source) -> None:  # type: ignore[override]
        try:
            prepared = _extract_image_from_mimedata(source)
        except Exception as exc:
            self.image_error.emit(str(exc))
            return
        if prepared is not None:
            self.image_pasted.emit(prepared)
            return
        super().insertFromMimeData(source)


class DropZoneWidget(QFrame):
    """Область перетаскивания, выбора файла и крупного предпросмотра скриншота."""

    image_selected = Signal(object)  # PreparedImage
    image_error = Signal(str)
    cleared = Signal()

    def __init__(self, palette: ThemePalette, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("dropZone")
        self.setAcceptDrops(True)
        self.setMinimumHeight(230)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("dragActive", False)
        self.setProperty("hasImage", False)

        self._palette = palette
        self._prepared: Optional[PreparedImage] = None
        self._full_pixmap = QPixmap()

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(8)

        # Пустое состояние
        self._empty_box = QWidget(self)
        empty_layout = QVBoxLayout(self._empty_box)
        empty_layout.setContentsMargins(12, 24, 12, 24)
        empty_layout.setSpacing(8)
        empty_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._cam_icon_label = QLabel(self._empty_box)
        self._cam_icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._title_label = QLabel(
            "Вставьте скриншот (Ctrl+V)\nили перетащите файл сюда", self._empty_box
        )
        self._title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._hint_label = QLabel(
            "Нажмите, чтобы выбрать картинку • PNG, JPG, WEBP, BMP", self._empty_box
        )
        self._hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        empty_layout.addWidget(self._cam_icon_label)
        empty_layout.addWidget(self._title_label)
        empty_layout.addWidget(self._hint_label)
        root.addWidget(self._empty_box, 1)

        # Состояние с картинкой
        self._preview_box = QWidget(self)
        preview_layout = QVBoxLayout(self._preview_box)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.setSpacing(8)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        self._info_label = QLabel("", self._preview_box)
        self._info_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        self._clear_btn = QToolButton(self._preview_box)
        self._clear_btn.setObjectName("clearImgBtn")
        self._clear_btn.setToolTip("Убрать скриншот")
        self._clear_btn.setIconSize(QSize(13, 13))
        self._clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._clear_btn.clicked.connect(self.clear_image)

        top_row.addWidget(self._info_label, 1)
        top_row.addWidget(self._clear_btn, 0)

        self._thumb_label = QLabel(self._preview_box)
        self._thumb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._thumb_label.setMinimumHeight(185)

        preview_layout.addLayout(top_row)
        preview_layout.addWidget(self._thumb_label, 1)
        self._preview_box.setVisible(False)
        root.addWidget(self._preview_box, 1)

        self.apply_theme(palette)

    def apply_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        cam_icon = make_ui_icon("camera", palette.accent_soft_text if palette.is_dark else palette.accent, size=40)
        self._cam_icon_label.setPixmap(cam_icon.pixmap(40, 40))
        self._title_label.setStyleSheet(
            f"font-weight: 600; font-size: 14px; color: {palette.text};"
        )
        self._hint_label.setStyleSheet(
            f"font-size: 11px; color: {palette.text_muted};"
        )
        self._info_label.setStyleSheet(
            f"font-size: 11px; color: {palette.text_secondary};"
        )
        self._clear_btn.setIcon(make_ui_icon("clear", palette.text_secondary, size=13))
        self._thumb_label.setStyleSheet(
            f"background-color: {palette.card_bg}; border: 1px solid {palette.card_border}; border-radius: 7px;"
        )

    def current_image(self) -> Optional[PreparedImage]:
        return self._prepared

    def set_image(self, prepared: PreparedImage) -> None:
        self._prepared = prepared
        pixmap = QPixmap()
        pixmap.loadFromData(prepared.data)
        self._full_pixmap = pixmap
        self._update_thumbnail()
        self._info_label.setText(
            f"{prepared.filename}  •  {prepared.width}×{prepared.height}  •  {_format_size_kb(len(prepared.data))}"
        )
        self._empty_box.setVisible(False)
        self._preview_box.setVisible(True)
        self._set_style_prop("hasImage", True)
        self.setCursor(Qt.CursorShape.ArrowCursor)

    def clear_image(self) -> None:
        self._prepared = None
        self._full_pixmap = QPixmap()
        self._thumb_label.clear()
        self._info_label.clear()
        self._preview_box.setVisible(False)
        self._empty_box.setVisible(True)
        self._set_style_prop("hasImage", False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cleared.emit()

    def _update_thumbnail(self) -> None:
        if self._full_pixmap.isNull():
            return
        max_w = max(260, min(self.width() - 36, 460))
        max_h = max(185, min(self.height() - 62, 260))
        scaled = self._full_pixmap.scaled(
            QSize(max_w, max_h),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self._thumb_label.setPixmap(scaled)

    def _set_style_prop(self, name: str, value: bool) -> None:
        self.setProperty(name, value)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        if self._prepared is not None:
            self._update_thumbnail()

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton and self._prepared is None:
            self.browse_file()
            return
        super().mousePressEvent(event)

    def browse_file(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Выберите скриншот",
            "",
            "Изображения (*.png *.jpg *.jpeg *.webp *.bmp *.gif *.tif *.tiff)",
        )
        if not file_path:
            return
        try:
            prepared = load_image_file(Path(file_path))
        except Exception as exc:
            self.image_error.emit(str(exc))
            return
        self.set_image(prepared)
        self.image_selected.emit(prepared)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # type: ignore[override]
        mime = event.mimeData()
        if mime.hasImage():
            event.acceptProposedAction()
            self._set_style_prop("dragActive", True)
            return
        if mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in IMAGE_EXTENSIONS:
                    event.acceptProposedAction()
                    self._set_style_prop("dragActive", True)
                    return
        event.ignore()

    def dragLeaveEvent(self, event) -> None:  # type: ignore[override]
        self._set_style_prop("dragActive", False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # type: ignore[override]
        self._set_style_prop("dragActive", False)
        try:
            prepared = _extract_image_from_mimedata(event.mimeData())
        except Exception as exc:
            self.image_error.emit(str(exc))
            event.ignore()
            return

        if prepared is None:
            event.ignore()
            return

        event.acceptProposedAction()
        self.set_image(prepared)
        self.image_selected.emit(prepared)


class SettingsDialog(QDialog):
    """Окно настроек (Битрикс24 / AI / Почта / Обновления)."""

    def __init__(
        self,
        config: AppConfig,
        app_icon: QIcon,
        palette: ThemePalette,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._icon = app_icon
        self._palette = palette
        self.setWindowTitle(f"Настройки — {APP_NAME}")
        self.setWindowIcon(app_icon)
        self.setMinimumWidth(590)
        self.setModal(True)

        self._config = config.model_copy(deep=True)
        self._check_worker: Optional[WebhookCheckWorker] = None
        self._projects_worker: Optional[ProjectsLoadWorker] = None
        self._smtp_worker: Optional[SmtpCheckWorker] = None
        self._models_worker: Optional[OpenAIModelsWorker] = None
        self._update_check_worker: Optional[UpdateCheckWorker] = None
        self._found_update: Optional[UpdateInfo] = None
        self._pending_update: Optional[UpdateInfo] = None

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        self._tabs = QTabWidget(self)
        self._tabs.setIconSize(QSize(15, 15))
        self._tabs.tabBar().setDrawBase(False)
        self._tab_icon_names = ("webhook", "sparkle", "mail", "update")
        self._tabs.addTab(
            self._build_bitrix_tab(),
            make_ui_icon("webhook", palette.text_secondary, 15),
            "Битрикс24",
        )
        self._tabs.addTab(
            self._build_ai_tab(),
            make_ui_icon("sparkle", palette.text_secondary, 15),
            "AI",
        )
        self._tabs.addTab(
            self._build_email_tab(),
            make_ui_icon("mail", palette.text_secondary, 15),
            "Почта (запасной)",
        )
        self._tabs.addTab(
            self._build_updates_tab(),
            make_ui_icon("update", palette.text_secondary, 15),
            "Обновления",
        )
        self._tabs.currentChanged.connect(self._refresh_tab_icons)
        self._refresh_tab_icons(self._tabs.currentIndex())
        root.addWidget(self._tabs)

        # Тема и общие параметры приложения
        prefs_row = QHBoxLayout()
        prefs_row.setSpacing(10)

        theme_icon = QLabel(self)
        theme_icon.setPixmap(make_ui_icon("theme", palette.text_secondary, 15).pixmap(15, 15))
        theme_lbl = QLabel("Тема:", self)
        self._theme_combo = QComboBox(self)
        selected_theme_idx = 0
        for idx, (mode_id, mode_label) in enumerate(THEME_MODES):
            self._theme_combo.addItem(mode_label, mode_id)
            if mode_id == self._config.theme_mode:
                selected_theme_idx = idx
        self._theme_combo.setCurrentIndex(selected_theme_idx)

        self._tray_cb = QCheckBox("Сворачивать в трей", self)
        self._tray_cb.setChecked(self._config.minimize_to_tray)
        self._notif_cb = QCheckBox("Уведомления Windows", self)
        self._notif_cb.setChecked(self._config.show_notifications)

        prefs_row.addWidget(theme_icon)
        prefs_row.addWidget(theme_lbl)
        prefs_row.addWidget(self._theme_combo)
        prefs_row.addSpacing(8)
        prefs_row.addWidget(self._tray_cb)
        prefs_row.addWidget(self._notif_cb)
        prefs_row.addStretch(1)
        root.addLayout(prefs_row)

        # Кнопки Сохранить / Отмена
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)

        cancel_btn = QPushButton("Отмена", self)
        cancel_btn.setObjectName("secondaryBtn")
        cancel_btn.setIcon(make_ui_icon("clear", palette.text_secondary, 14))
        cancel_btn.setIconSize(QSize(14, 14))
        cancel_btn.clicked.connect(self.reject)

        save_btn = QPushButton("Сохранить", self)
        save_btn.setObjectName("primaryBtn")
        save_btn.setIcon(make_ui_icon("check", palette.accent_text, 15))
        save_btn.setIconSize(QSize(15, 15))
        save_btn.clicked.connect(self._on_save)

        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(save_btn)
        root.addLayout(btn_row)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        apply_windows_titlebar_theme(int(self.winId()), self._palette.is_dark)

    def open_tab(self, index: int) -> None:
        if 0 <= index < self._tabs.count():
            self._tabs.setCurrentIndex(index)

    def _refresh_tab_icons(self, active_index: int) -> None:
        for idx, icon_name in enumerate(self._tab_icon_names):
            color = (
                self._palette.accent_soft_text
                if idx == active_index
                else self._palette.text_secondary
            )
            self._tabs.setTabIcon(idx, make_ui_icon(icon_name, color, 15))

    def updated_config(self) -> AppConfig:
        return self._config

    def pending_update(self) -> Optional[UpdateInfo]:
        return self._pending_update

    def _set_status(self, label: QLabel, text: str, kind: Literal["neutral", "ok", "error"] = "neutral") -> None:
        color = {
            "neutral": self._palette.text_secondary,
            "ok": self._palette.success,
            "error": self._palette.danger,
        }[kind]
        label.setStyleSheet(f"font-size: 11px; color: {color};")
        label.setText(text)

    def _make_secret_row(self, value: str, placeholder: str) -> tuple[QWidget, QLineEdit]:
        container = QWidget(self)
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        edit = QLineEdit(value, container)
        edit.setEchoMode(QLineEdit.EchoMode.Password)
        edit.setPlaceholderText(placeholder)

        toggle = QToolButton(container)
        toggle.setObjectName("iconBtn")
        toggle.setCheckable(True)
        toggle.setIcon(make_ui_icon("eye", self._palette.text_secondary, 15))
        toggle.setIconSize(QSize(15, 15))
        toggle.setToolTip("Показать / скрыть")

        def _toggle_echo(checked: bool) -> None:
            edit.setEchoMode(QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password)
            toggle.setIcon(
                make_ui_icon("eye_off" if checked else "eye", self._palette.text_secondary, 15)
            )

        toggle.toggled.connect(_toggle_echo)
        layout.addWidget(edit, 1)
        layout.addWidget(toggle, 0)
        return container, edit

    def _link_style(self) -> str:
        link_color = self._palette.accent_soft_text if self._palette.is_dark else self._palette.accent
        return link_color

    def _build_bitrix_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        mode_row = QHBoxLayout()
        mode_label = QLabel("Способ отправки:", page)
        mode_label.setStyleSheet("font-weight: 600;")
        self._mode_webhook = QRadioButton("Вебхук Битрикс24 (рекомендуется)", page)
        self._mode_email = QRadioButton("Почта Gmail SMTP", page)
        self._mode_group = QButtonGroup(page)
        self._mode_group.addButton(self._mode_webhook)
        self._mode_group.addButton(self._mode_email)
        if self._config.delivery_mode == "email":
            self._mode_email.setChecked(True)
        else:
            self._mode_webhook.setChecked(True)
        mode_row.addWidget(mode_label)
        mode_row.addWidget(self._mode_webhook)
        mode_row.addWidget(self._mode_email)
        mode_row.addStretch(1)
        layout.addLayout(mode_row)

        form = QFormLayout()
        form.setSpacing(8)

        self._webhook_edit = QLineEdit(self._config.bitrix_webhook_url, page)
        self._webhook_edit.setPlaceholderText("https://ваш-портал.ru/rest/123/код/")
        form.addRow("URL вебхука:", self._webhook_edit)

        webhook_actions = QHBoxLayout()
        self._check_webhook_btn = QPushButton("Проверить вебхук", page)
        self._check_webhook_btn.setObjectName("secondaryBtn")
        self._check_webhook_btn.setIcon(make_ui_icon("check", self._palette.text_secondary, 14))
        self._check_webhook_btn.setIconSize(QSize(14, 14))
        self._check_webhook_btn.clicked.connect(self._on_check_webhook)

        self._load_projects_btn = QPushButton("Обновить проекты", page)
        self._load_projects_btn.setObjectName("secondaryBtn")
        self._load_projects_btn.setIcon(make_ui_icon("refresh", self._palette.text_secondary, 14))
        self._load_projects_btn.setIconSize(QSize(14, 14))
        self._load_projects_btn.clicked.connect(self._on_load_projects)

        webhook_actions.addWidget(self._check_webhook_btn)
        webhook_actions.addWidget(self._load_projects_btn)
        webhook_actions.addStretch(1)
        form.addRow("", webhook_actions)

        self._webhook_status = QLabel("", page)
        self._webhook_status.setWordWrap(True)
        self._set_status(self._webhook_status, "", "neutral")
        form.addRow("", self._webhook_status)

        self._project_combo = QComboBox(page)
        self._project_combo.addItem("Без проекта (личные входящие)", "")
        if self._config.bitrix_group_id:
            label = self._config.bitrix_group_name or f"Проект #{self._config.bitrix_group_id}"
            self._project_combo.addItem(
                f"{label} (#{self._config.bitrix_group_id})",
                self._config.bitrix_group_id,
            )
            self._project_combo.setCurrentIndex(1)
        form.addRow("Проект по умолчанию:", self._project_combo)

        self._responsible_edit = QLineEdit(self._config.bitrix_responsible_id, page)
        self._responsible_edit.setPlaceholderText("Оставьте пустым, чтобы ставить на себя")
        form.addRow("ID ответственного:", self._responsible_edit)

        self._tags_edit = QLineEdit(self._config.default_tags, page)
        self._tags_edit.setPlaceholderText("Например: входящие, скриншот (через запятую)")
        form.addRow("Теги по умолчанию:", self._tags_edit)

        self._folder_edit = QLineEdit(self._config.disk_folder_name, page)
        self._folder_edit.setPlaceholderText("Скриншоты для задач")
        form.addRow("Папка на Диске:", self._folder_edit)

        layout.addLayout(form)

        self._attach_cb = QCheckBox("Прикреплять скриншот к задаче (нужно право «Диск»)", page)
        self._attach_cb.setChecked(self._config.attach_screenshot)
        self._deadline_cb = QCheckBox("Автоматически распознавать срок (дедлайн)", page)
        self._deadline_cb.setChecked(self._config.auto_deadline)
        self._auto_link_cb = QCheckBox(
            "ИИ-связи с задачами (подзадача / связанная / новая)", page
        )
        self._auto_link_cb.setChecked(self._config.auto_link_tasks)
        self._auto_link_cb.setToolTip(
            "Загружает список открытых задач Битрикс24 и позволяет AI привязывать скриншот "
            "как подзадачу (PARENT_ID) или связанную задачу (DEPENDS_ON)."
        )
        layout.addWidget(self._attach_cb)
        layout.addWidget(self._deadline_cb)
        layout.addWidget(self._auto_link_cb)
        layout.addStretch(1)
        return page

    def _build_ai_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        prov_row = QHBoxLayout()
        prov_label = QLabel("Провайдер AI:", page)
        prov_label.setStyleSheet("font-weight: 600;")
        self._prov_gemini = QRadioButton("Google Gemini", page)
        self._prov_openai = QRadioButton("OpenAI-совместимый (без VPN)", page)
        self._prov_group = QButtonGroup(page)
        self._prov_group.addButton(self._prov_gemini)
        self._prov_group.addButton(self._prov_openai)
        prov_row.addWidget(prov_label)
        prov_row.addWidget(self._prov_gemini)
        prov_row.addWidget(self._prov_openai)
        prov_row.addStretch(1)
        layout.addLayout(prov_row)

        self._ai_stack = QStackedWidget(page)
        lc = self._link_style()

        # Страница 0: Google Gemini
        gemini_page = QWidget(self._ai_stack)
        g_layout = QVBoxLayout(gemini_page)
        g_layout.setContentsMargins(0, 4, 0, 0)
        g_layout.setSpacing(8)
        g_form = QFormLayout()
        g_form.setSpacing(8)

        key_row, self._gemini_key_edit = self._make_secret_row(
            self._config.gemini_api_key,
            "AIza...",
        )
        g_form.addRow("API-ключ Gemini:", key_row)

        key_link = QLabel(
            f'<a style="color: {lc};" href="https://aistudio.google.com/apikey">'
            "Получить бесплатный ключ в Google AI Studio ↗</a>",
            gemini_page,
        )
        key_link.setOpenExternalLinks(True)
        key_link.setStyleSheet("font-size: 11px;")
        g_form.addRow("", key_link)

        self._model_combo = QComboBox(gemini_page)
        selected_idx = 0
        for idx, (model_id, label) in enumerate(GEMINI_MODELS):
            self._model_combo.addItem(label, model_id)
            if model_id == self._config.gemini_model:
                selected_idx = idx
        self._model_combo.setCurrentIndex(selected_idx)
        g_form.addRow("Модель:", self._model_combo)

        self._proxy_edit = QLineEdit(self._config.gemini_proxy, gemini_page)
        self._proxy_edit.setPlaceholderText("Необязательно: http://user:pass@host:port или socks5://...")
        g_form.addRow("Прокси для Gemini:", self._proxy_edit)

        self._base_url_edit = QLineEdit(self._config.gemini_base_url, gemini_page)
        self._base_url_edit.setPlaceholderText("Необязательно: свой Base URL прокси-шлюза")
        g_form.addRow("Custom Base URL:", self._base_url_edit)

        g_layout.addLayout(g_form)
        g_note = QLabel(
            "Если Google Gemini отвечает ошибкой региона, включите VPN, укажите прокси "
            "или переключитесь на OpenAI-совместимый сервис (ProxyAPI / VseGPT / OpenRouter).",
            gemini_page,
        )
        g_note.setWordWrap(True)
        g_note.setStyleSheet(f"font-size: 11px; color: {self._palette.text_muted};")
        g_layout.addWidget(g_note)
        g_layout.addStretch(1)
        self._ai_stack.addWidget(gemini_page)

        # Страница 1: OpenAI-совместимый API
        openai_page = QWidget(self._ai_stack)
        o_layout = QVBoxLayout(openai_page)
        o_layout.setContentsMargins(0, 4, 0, 0)
        o_layout.setSpacing(8)
        o_form = QFormLayout()
        o_form.setSpacing(8)

        self._openai_preset_combo = QComboBox(openai_page)
        current_preset_idx = len(OPENAI_PRESETS) - 1
        cur_url_norm = self._config.openai_base_url.strip().rstrip("/").lower()
        for idx, (preset_id, label, url, default_model) in enumerate(OPENAI_PRESETS):
            self._openai_preset_combo.addItem(label, (preset_id, url, default_model))
            if url and url.rstrip("/").lower() == cur_url_norm:
                current_preset_idx = idx
        self._openai_preset_combo.setCurrentIndex(current_preset_idx)
        self._openai_preset_combo.currentIndexChanged.connect(self._on_openai_preset_changed)
        o_form.addRow("Пресет:", self._openai_preset_combo)

        self._openai_url_edit = QLineEdit(self._config.openai_base_url, openai_page)
        self._openai_url_edit.setPlaceholderText("https://api.proxyapi.ru/openai/v1")
        o_form.addRow("Base URL:", self._openai_url_edit)

        o_key_row, self._openai_key_edit = self._make_secret_row(
            self._config.openai_api_key,
            "sk-...",
        )
        o_form.addRow("API-ключ:", o_key_row)

        model_row = QHBoxLayout()
        self._openai_model_combo = QComboBox(openai_page)
        self._openai_model_combo.setEditable(True)
        cur_model = self._config.openai_model.strip() or "gpt-4o-mini"
        self._openai_model_combo.addItem(cur_model)
        self._openai_model_combo.setCurrentText(cur_model)

        self._load_models_btn = QPushButton("Загрузить модели", openai_page)
        self._load_models_btn.setObjectName("secondaryBtn")
        self._load_models_btn.setIcon(make_ui_icon("refresh", self._palette.text_secondary, 14))
        self._load_models_btn.setIconSize(QSize(14, 14))
        self._load_models_btn.clicked.connect(self._on_load_openai_models)

        model_row.addWidget(self._openai_model_combo, 1)
        model_row.addWidget(self._load_models_btn, 0)
        o_form.addRow("Модель:", model_row)

        self._openai_proxy_edit = QLineEdit(self._config.openai_proxy, openai_page)
        self._openai_proxy_edit.setPlaceholderText("Необязательно (для РФ-сервисов не нужен)")
        o_form.addRow("Прокси:", self._openai_proxy_edit)

        self._openai_status = QLabel("", openai_page)
        self._openai_status.setWordWrap(True)
        self._set_status(self._openai_status, "", "neutral")
        o_form.addRow("", self._openai_status)

        o_layout.addLayout(o_form)
        o_layout.addStretch(1)
        self._ai_stack.addWidget(openai_page)

        layout.addWidget(self._ai_stack)

        prompt_form = QFormLayout()
        self._custom_prompt_edit = QPlainTextEdit(self._config.custom_prompt_instructions, page)
        self._custom_prompt_edit.setPlaceholderText(
            "Например: Всегда писать кратко, в заголовке добавлять [БАГ] для ошибок..."
        )
        self._custom_prompt_edit.setFixedHeight(70)
        prompt_form.addRow("Свои правила:", self._custom_prompt_edit)
        layout.addLayout(prompt_form)

        if self._config.ai_provider == "openai_compat":
            self._prov_openai.setChecked(True)
            self._ai_stack.setCurrentIndex(1)
        else:
            self._prov_gemini.setChecked(True)
            self._ai_stack.setCurrentIndex(0)

        self._prov_gemini.toggled.connect(
            lambda checked: self._ai_stack.setCurrentIndex(0 if checked else 1)
        )
        return page

    def _on_openai_preset_changed(self, index: int) -> None:
        data = self._openai_preset_combo.itemData(index)
        if not data:
            return
        preset_id, url, default_model = data
        if preset_id == "custom":
            return
        if url:
            self._openai_url_edit.setText(url)
        if default_model:
            self._openai_model_combo.setCurrentText(default_model)

    def _on_load_openai_models(self) -> None:
        base_url = self._openai_url_edit.text().strip()
        api_key = self._openai_key_edit.text().strip()
        proxy = self._openai_proxy_edit.text().strip()
        if not base_url or not api_key:
            self._set_status(self._openai_status, "Сначала заполните Base URL и API-ключ.", "error")
            return

        self._load_models_btn.setEnabled(False)
        self._set_status(self._openai_status, "Загружаю список моделей...", "neutral")

        self._models_worker = OpenAIModelsWorker(base_url, api_key, proxy, self)
        self._models_worker.loaded.connect(self._on_openai_models_loaded)
        self._models_worker.failed.connect(self._on_openai_models_failed)
        self._models_worker.start()

    def _on_openai_models_loaded(self, models: list) -> None:
        self._load_models_btn.setEnabled(True)
        current = self._openai_model_combo.currentText().strip()
        self._openai_model_combo.clear()
        for mid in models:
            self._openai_model_combo.addItem(mid)
        if current:
            self._openai_model_combo.setCurrentText(current)
        self._set_status(self._openai_status, f"Загружено моделей: {len(models)}.", "ok")

    def _on_openai_models_failed(self, err: str) -> None:
        self._load_models_btn.setEnabled(True)
        self._set_status(self._openai_status, err, "error")

    def _build_email_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        lc = self._link_style()
        hint = QLabel(
            "Запасной канал на случай, если вебхук временно недоступен. "
            "Письмо уходит на ваш личный адрес создания задач в Битрикс24.",
            page,
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(f"font-size: 11px; color: {self._palette.text_muted};")
        layout.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(8)

        self._task_email_edit = QLineEdit(self._config.bitrix_task_email, page)
        self._task_email_edit.setPlaceholderText(
            "fwd...@ваш-портал.ru (Профиль → Безопасность → Пересылка сообщений)"
        )
        form.addRow("Спец-адрес Битрикс24:", self._task_email_edit)

        self._smtp_user_edit = QLineEdit(self._config.smtp_username, page)
        self._smtp_user_edit.setPlaceholderText("example@gmail.com")
        form.addRow("E-mail Gmail:", self._smtp_user_edit)

        pwd_row, self._smtp_pass_edit = self._make_secret_row(
            self._config.smtp_password,
            "16 символов (пробелы удалятся автоматически)",
        )
        form.addRow("Пароль приложения:", pwd_row)

        pwd_link = QLabel(
            f'<a style="color: {lc};" href="https://myaccount.google.com/apppasswords">'
            "Создать пароль приложения Google ↗</a> (нужна двухэтапная аутентификация)",
            page,
        )
        pwd_link.setOpenExternalLinks(True)
        pwd_link.setWordWrap(True)
        pwd_link.setStyleSheet(f"font-size: 11px; color: {self._palette.text_secondary};")
        form.addRow("", pwd_link)

        self._smtp_host_edit = QLineEdit(self._config.smtp_host, page)
        form.addRow("SMTP-сервер:", self._smtp_host_edit)

        port_row = QHBoxLayout()
        self._smtp_port_spin = QSpinBox(page)
        self._smtp_port_spin.setRange(1, 65535)
        self._smtp_port_spin.setValue(int(self._config.smtp_port))
        self._smtp_ssl_cb = QCheckBox("Использовать SSL (порт 465)", page)
        self._smtp_ssl_cb.setChecked(self._config.smtp_use_ssl)
        self._smtp_ssl_cb.toggled.connect(
            lambda checked: self._smtp_port_spin.setValue(465 if checked else 587)
        )
        port_row.addWidget(self._smtp_port_spin)
        port_row.addWidget(self._smtp_ssl_cb)
        port_row.addStretch(1)
        form.addRow("Порт / SSL:", port_row)

        self._check_smtp_btn = QPushButton("Проверить SMTP", page)
        self._check_smtp_btn.setObjectName("secondaryBtn")
        self._check_smtp_btn.setIcon(make_ui_icon("check", self._palette.text_secondary, 14))
        self._check_smtp_btn.setIconSize(QSize(14, 14))
        self._check_smtp_btn.clicked.connect(self._on_check_smtp)
        form.addRow("", self._check_smtp_btn)

        self._smtp_status = QLabel("", page)
        self._smtp_status.setWordWrap(True)
        self._set_status(self._smtp_status, "", "neutral")
        form.addRow("", self._smtp_status)

        layout.addLayout(form)
        layout.addStretch(1)
        return page

    def _build_updates_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        lc = self._link_style()
        top_row = QHBoxLayout()
        app_ico = QLabel(page)
        app_ico.setPixmap(self._icon.pixmap(28, 28))
        ver_label = QLabel(f"<b>{APP_NAME}</b>  •  версия <b>v{__version__}</b>", page)
        ver_label.setStyleSheet(f"font-size: 13px; color: {self._palette.text};")
        top_row.addWidget(app_ico)
        top_row.addSpacing(4)
        top_row.addWidget(ver_label)
        top_row.addStretch(1)
        layout.addLayout(top_row)

        info_label = QLabel(
            "Обновление скачивается из публичного репозитория GitHub (токен не нужен). "
            "Все настройки, ключи и окружение (.venv) сохраняются автоматически.",
            page,
        )
        info_label.setWordWrap(True)
        info_label.setStyleSheet(f"font-size: 11px; color: {self._palette.text_muted};")
        layout.addWidget(info_label)

        form = QFormLayout()
        form.setSpacing(8)

        self._update_repo_edit = QLineEdit(self._config.update_repo, page)
        self._update_repo_edit.setPlaceholderText(DEFAULT_UPDATE_REPO)
        form.addRow("Репозиторий GitHub:", self._update_repo_edit)

        token_row, self._gh_token_edit = self._make_secret_row(
            self._config.github_token,
            "Необязательно (нужен только для приватного репозитория)",
        )
        form.addRow("Токен GitHub (необяз.):", token_row)

        token_link = QLabel(
            "Если переключитесь на приватный форк — создайте read-only токен: "
            f'<a style="color: {lc};" href="https://github.com/settings/personal-access-tokens/new">'
            "Fine-grained token ↗</a> (<b>Contents: Read-only</b>).",
            page,
        )
        token_link.setOpenExternalLinks(True)
        token_link.setWordWrap(True)
        token_link.setStyleSheet(f"font-size: 11px; color: {self._palette.text_secondary};")
        form.addRow("", token_link)

        layout.addLayout(form)

        self._auto_update_cb = QCheckBox("Проверять обновления при запуске программы", page)
        self._auto_update_cb.setChecked(self._config.auto_check_updates)
        layout.addWidget(self._auto_update_cb)

        actions_row = QHBoxLayout()
        self._check_update_btn = QPushButton("Проверить обновления", page)
        self._check_update_btn.setObjectName("secondaryBtn")
        self._check_update_btn.setIcon(make_ui_icon("refresh", self._palette.text_secondary, 14))
        self._check_update_btn.setIconSize(QSize(14, 14))
        self._check_update_btn.clicked.connect(self._on_check_updates)

        self._install_update_btn = QPushButton("Установить обновление", page)
        self._install_update_btn.setObjectName("primaryBtn")
        self._install_update_btn.setIcon(make_ui_icon("update", self._palette.accent_text, 14))
        self._install_update_btn.setIconSize(QSize(14, 14))
        self._install_update_btn.setEnabled(False)
        self._install_update_btn.clicked.connect(self._on_request_install_update)

        self._shortcut_btn = QPushButton(f"Ярлык «{APP_NAME}»", page)
        self._shortcut_btn.setObjectName("secondaryBtn")
        self._shortcut_btn.setIcon(make_ui_icon("shortcut", self._palette.text_secondary, 14))
        self._shortcut_btn.setIconSize(QSize(14, 14))
        self._shortcut_btn.setToolTip(f"Создать или обновить ярлык «{APP_NAME}» на рабочем столе")
        self._shortcut_btn.clicked.connect(self._on_refresh_shortcut)

        actions_row.addWidget(self._check_update_btn)
        actions_row.addWidget(self._install_update_btn)
        actions_row.addWidget(self._shortcut_btn)
        actions_row.addStretch(1)
        layout.addLayout(actions_row)

        self._update_status = QLabel("", page)
        self._update_status.setWordWrap(True)
        self._set_status(self._update_status, "", "neutral")
        layout.addWidget(self._update_status)

        layout.addStretch(1)
        return page

    def _on_refresh_shortcut(self) -> None:
        if os.name != "nt":
            self._set_status(
                self._update_status,
                "Создание ярлыка на рабочем столе доступно на Windows.",
                "neutral",
            )
            return
        try:
            create_or_update_desktop_shortcut(get_app_dir(), remove_legacy=True)
            self._set_status(
                self._update_status,
                f"Ярлык «{APP_NAME}» с иконкой обновлён на рабочем столе.",
                "ok",
            )
        except Exception as exc:
            self._set_status(
                self._update_status,
                f"Не удалось обновить ярлык: {exc}",
                "error",
            )

    def _on_check_updates(self) -> None:
        temp_cfg = self._collect_config()
        self._check_update_btn.setEnabled(False)
        self._install_update_btn.setEnabled(False)
        self._found_update = None
        self._set_status(self._update_status, "Проверяю релизы на GitHub...", "neutral")

        self._update_check_worker = UpdateCheckWorker(temp_cfg, self)
        self._update_check_worker.checked.connect(self._on_updates_checked)
        self._update_check_worker.failed.connect(self._on_updates_check_failed)
        self._update_check_worker.start()

    def _on_updates_checked(self, info: UpdateInfo) -> None:
        self._check_update_btn.setEnabled(True)
        if info.has_update:
            self._found_update = info
            self._install_update_btn.setEnabled(True)
            self._install_update_btn.setText(f"Установить v{info.latest_version}")
            notes = f"\n{info.release_notes[:300]}" if info.release_notes else ""
            self._set_status(
                self._update_status,
                f"Доступно обновление: v{info.latest_version} (текущая v{info.current_version}).{notes}",
                "ok",
            )
        else:
            self._install_update_btn.setText("Установить обновление")
            self._set_status(
                self._update_status,
                f"У вас установлена последняя версия (v{info.current_version}).",
                "ok",
            )

    def _on_updates_check_failed(self, err: str) -> None:
        self._check_update_btn.setEnabled(True)
        self._set_status(self._update_status, err, "error")

    def _on_request_install_update(self) -> None:
        if self._found_update is None:
            return
        self._config = self._collect_config()
        save_config(self._config)
        self._pending_update = self._found_update
        self.accept()

    def _on_check_webhook(self) -> None:
        url = self._webhook_edit.text().strip()
        if not url:
            self._set_status(self._webhook_status, "Сначала вставьте URL входящего вебхука.", "error")
            return

        self._check_webhook_btn.setEnabled(False)
        self._set_status(self._webhook_status, "Проверяю подключение...", "neutral")

        self._check_worker = WebhookCheckWorker(url, self)
        self._check_worker.finished_check.connect(self._on_webhook_checked)
        self._check_worker.failed.connect(self._on_webhook_check_failed)
        self._check_worker.start()

    def _on_webhook_checked(self, result: ConnectionCheckResult) -> None:
        self._check_webhook_btn.setEnabled(True)
        self._set_status(
            self._webhook_status,
            "\n".join(result.messages),
            "ok" if result.ok else "error",
        )

    def _on_webhook_check_failed(self, err: str) -> None:
        self._check_webhook_btn.setEnabled(True)
        self._set_status(self._webhook_status, err, "error")

    def _on_load_projects(self) -> None:
        url = self._webhook_edit.text().strip()
        if not url:
            self._set_status(self._webhook_status, "Сначала вставьте URL входящего вебхука.", "error")
            return

        self._load_projects_btn.setEnabled(False)
        self._set_status(self._webhook_status, "Загружаю список проектов...", "neutral")

        self._projects_worker = ProjectsLoadWorker(url, self)
        self._projects_worker.loaded.connect(self._on_projects_loaded)
        self._projects_worker.failed.connect(self._on_projects_failed)
        self._projects_worker.start()

    def _on_projects_loaded(self, projects: list) -> None:
        self._load_projects_btn.setEnabled(True)
        selected_gid = self._project_combo.currentData() or self._config.bitrix_group_id
        self._project_combo.clear()
        self._project_combo.addItem("Без проекта (личные входящие)", "")
        target_index = 0
        for idx, (gid, gname) in enumerate(projects, start=1):
            self._project_combo.addItem(f"{gname} (#{gid})", str(gid))
            if str(gid) == str(selected_gid):
                target_index = idx
        self._project_combo.setCurrentIndex(target_index)
        self._set_status(self._webhook_status, f"Проекты обновлены (найдено: {len(projects)}).", "ok")

    def _on_projects_failed(self, err: str) -> None:
        self._load_projects_btn.setEnabled(True)
        self._set_status(self._webhook_status, f"Не удалось загрузить проекты: {err}", "error")

    def _on_check_smtp(self) -> None:
        temp_cfg = self._collect_config()
        self._check_smtp_btn.setEnabled(False)
        self._set_status(self._smtp_status, "Проверяю SMTP...", "neutral")

        self._smtp_worker = SmtpCheckWorker(temp_cfg, self)
        self._smtp_worker.succeeded.connect(self._on_smtp_ok)
        self._smtp_worker.failed.connect(self._on_smtp_fail)
        self._smtp_worker.start()

    def _on_smtp_ok(self, msg: str) -> None:
        self._check_smtp_btn.setEnabled(True)
        self._set_status(self._smtp_status, msg, "ok")

    def _on_smtp_fail(self, err: str) -> None:
        self._check_smtp_btn.setEnabled(True)
        self._set_status(self._smtp_status, err, "error")

    def _collect_config(self) -> AppConfig:
        group_id = str(self._project_combo.currentData() or "").strip()
        group_name = ""
        if group_id:
            text = self._project_combo.currentText()
            marker = f" (#{group_id})"
            group_name = text[: -len(marker)].strip() if text.endswith(marker) else text

        return self._config.model_copy(
            update={
                "delivery_mode": "email" if self._mode_email.isChecked() else "webhook",
                "bitrix_webhook_url": self._webhook_edit.text().strip(),
                "bitrix_group_id": group_id,
                "bitrix_group_name": group_name,
                "bitrix_responsible_id": self._responsible_edit.text().strip(),
                "default_tags": self._tags_edit.text().strip(),
                "disk_folder_name": self._folder_edit.text().strip() or "Скриншоты для задач",
                "attach_screenshot": self._attach_cb.isChecked(),
                "auto_deadline": self._deadline_cb.isChecked(),
                "auto_link_tasks": self._auto_link_cb.isChecked(),
                "ai_provider": "openai_compat" if self._prov_openai.isChecked() else "gemini",
                "gemini_api_key": self._gemini_key_edit.text().strip(),
                "gemini_model": str(self._model_combo.currentData() or "gemini-4-hydrogen"),
                "gemini_proxy": self._proxy_edit.text().strip(),
                "gemini_base_url": self._base_url_edit.text().strip(),
                "openai_base_url": self._openai_url_edit.text().strip(),
                "openai_api_key": self._openai_key_edit.text().strip(),
                "openai_model": self._openai_model_combo.currentText().strip(),
                "openai_proxy": self._openai_proxy_edit.text().strip(),
                "custom_prompt_instructions": self._custom_prompt_edit.toPlainText().strip(),
                "bitrix_task_email": self._task_email_edit.text().strip(),
                "smtp_username": self._smtp_user_edit.text().strip(),
                "smtp_password": self._smtp_pass_edit.text().strip(),
                "smtp_host": self._smtp_host_edit.text().strip() or "smtp.gmail.com",
                "smtp_port": int(self._smtp_port_spin.value()),
                "smtp_use_ssl": self._smtp_ssl_cb.isChecked(),
                "update_repo": self._update_repo_edit.text().strip() or DEFAULT_UPDATE_REPO,
                "github_token": self._gh_token_edit.text().strip(),
                "auto_check_updates": self._auto_update_cb.isChecked(),
                "theme_mode": str(self._theme_combo.currentData() or "system"),
                "minimize_to_tray": self._tray_cb.isChecked(),
                "show_notifications": self._notif_cb.isChecked(),
            }
        )

    def _on_save(self) -> None:
        resp_id = self._responsible_edit.text().strip()
        if resp_id and not resp_id.isdigit():
            QMessageBox.warning(
                self,
                "Проверьте поле",
                "ID ответственного должен быть числом (или оставьте поле пустым).",
            )
            return

        self._config = self._collect_config()
        save_config(self._config)
        self.accept()

    def _wait_workers(self) -> None:
        for worker in (
            self._check_worker,
            self._projects_worker,
            self._smtp_worker,
            self._models_worker,
            self._update_check_worker,
        ):
            if worker is not None and worker.isRunning():
                worker.wait(1500)

    def done(self, result: int) -> None:  # type: ignore[override]
        self._wait_workers()
        super().done(result)


class RecentTaskCard(QFrame):
    """Карточка последней созданной задачи без обрезания текста и с тёмной/светлой темой."""

    def __init__(
        self,
        result: TaskResult,
        palette: ThemePalette,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("recentCard")
        self._result = result

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)

        safe_title = html.escape(result.title)
        self._title_lbl = QLabel(f"<b>{safe_title}</b>", self)
        self._title_lbl.setWordWrap(True)
        self._title_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(self._title_lbl)

        self._relation_lbl: Optional[QLabel] = None
        if result.relation_type in ("subtask", "related") and result.relation_task_id:
            prefix = "↳ Подзадача к" if result.relation_type == "subtask" else "↔ Связана с"
            rel_title = (result.relation_task_title or "").strip()
            short_title = (rel_title[:42].rstrip() + "…") if len(rel_title) > 43 else rel_title
            label_text = f"{prefix} #{result.relation_task_id}"
            if short_title:
                label_text += f": {short_title}"
            self._relation_lbl = QLabel(self)
            self._relation_lbl.setWordWrap(True)
            self._relation_lbl.setOpenExternalLinks(True)
            tip_parts = []
            if rel_title:
                tip_parts.append(f"#{result.relation_task_id}: {rel_title}")
            if result.relation_reason:
                tip_parts.append(f"Причина: {result.relation_reason}")
            if tip_parts:
                self._relation_lbl.setToolTip("\n".join(tip_parts))
            self._relation_raw_text = label_text
            layout.addWidget(self._relation_lbl)
        else:
            self._relation_raw_text = ""

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(8)

        meta_parts = [result.created_at, "Вебхук" if result.mode == "webhook" else "Почта"]
        if result.timings is not None:
            meta_parts.append(f"{result.timings.total_sec:.1f} с")
        if result.warnings:
            meta_parts.append("без вложения")
        self._meta_lbl = QLabel(" • ".join(meta_parts), self)
        if result.timings is not None:
            self._meta_lbl.setToolTip(result.timings.format_short())
        footer.addWidget(self._meta_lbl, 1)

        self._open_btn: Optional[QPushButton] = None
        self._email_badge: Optional[QLabel] = None
        if result.task_url and result.task_id:
            self._open_btn = QPushButton(f"Открыть #{result.task_id}", self)
            self._open_btn.setObjectName("secondaryBtn")
            self._open_btn.setIconSize(QSize(13, 13))
            self._open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._open_btn.clicked.connect(
                lambda _checked=False, url=result.task_url: QDesktopServices.openUrl(QUrl(url))
            )
            footer.addWidget(self._open_btn, 0)
        elif result.mode == "email":
            self._email_badge = QLabel("Отправлено", self)
            footer.addWidget(self._email_badge, 0)

        layout.addLayout(footer)
        self.apply_theme(palette)

    def apply_theme(self, palette: ThemePalette) -> None:
        self._title_lbl.setStyleSheet(f"font-size: 12.5px; color: {palette.text};")
        self._meta_lbl.setStyleSheet(f"font-size: 11px; color: {palette.text_muted};")
        if self._relation_lbl is not None:
            link_color = palette.accent_soft_text if palette.is_dark else palette.accent
            safe_rel = html.escape(self._relation_raw_text)
            if self._result.relation_task_url:
                safe_url = html.escape(self._result.relation_task_url, quote=True)
                self._relation_lbl.setText(
                    f'<a style="color: {link_color}; text-decoration: none;" href="{safe_url}">{safe_rel}</a>'
                )
            else:
                self._relation_lbl.setText(safe_rel)
            self._relation_lbl.setStyleSheet(
                f"font-size: 11px; color: {link_color}; "
                f"background-color: {palette.accent_soft_bg}; "
                f"border: 1px solid {palette.accent_soft_border}; "
                "border-radius: 6px; padding: 3px 7px;"
            )
        if self._open_btn is not None:
            self._open_btn.setIcon(make_ui_icon("external", palette.text_secondary, 13))
        if self._email_badge is not None:
            self._email_badge.setStyleSheet(
                f"font-size: 11px; font-weight: 600; color: {palette.success}; "
                f"background-color: {palette.success_soft_bg}; "
                f"border: 1px solid {palette.success_soft_border}; "
                "border-radius: 6px; padding: 2px 8px;"
            )


class MainWindow(QMainWindow):
    """Стандартное окно «Задачника» в стиле Windows 11 Fluent."""

    def __init__(self, app_icon: QIcon) -> None:
        super().__init__()
        self._icon = app_icon
        self._config = load_config()
        self._send_worker: Optional[SendWorker] = None
        self._warmup_worker: Optional[ActiveTasksWarmupWorker] = None
        self._update_check_worker: Optional[UpdateCheckWorker] = None
        self._update_download_worker: Optional[UpdateDownloadWorker] = None
        self._available_update: Optional[UpdateInfo] = None
        self._is_quitting = False
        self._tray_hint_shown = False
        self._status_kind: Literal["neutral", "success", "error"] = "neutral"
        self._recent_cards: list[RecentTaskCard] = []

        # Одноразовая миграция со старого мини-окна v1.1.0 на стандартное окно v1.2.0
        if self._config.layout_version < LAYOUT_VERSION:
            self._config.always_on_top = False
            self._config.window_geometry_b64 = ""
            self._config.layout_version = LAYOUT_VERSION
            try:
                save_config(self._config)
            except OSError:
                pass

        self._is_dark = resolve_is_dark(self._config.theme_mode, _detect_qt_dark())
        self._palette = get_palette(self._is_dark)

        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(app_icon)
        self.resize(780, 620)
        self.setMinimumSize(640, 500)

        self._restore_geometry()
        self._apply_always_on_top(self._config.always_on_top, initial=True)

        self._build_ui()
        self._setup_shortcuts()
        self._setup_tray()
        self._apply_theme(self._is_dark)
        self._connect_system_theme_signal()

        QTimer.singleShot(1800, self._check_updates_silently)
        QTimer.singleShot(2500, self._warmup_active_tasks)
        self._update_timer = QTimer(self)
        self._update_timer.setInterval(4 * 60 * 60 * 1000)
        self._update_timer.timeout.connect(self._check_updates_silently)
        self._update_timer.start()

    def _connect_system_theme_signal(self) -> None:
        app = QApplication.instance()
        if app is None:
            return
        hints = app.styleHints()
        if hasattr(hints, "colorSchemeChanged"):
            hints.colorSchemeChanged.connect(self._on_system_theme_changed)

    def _on_system_theme_changed(self, scheme=None) -> None:
        if self._config.theme_mode != "system":
            return
        qt_dark: Optional[bool] = None
        if scheme is not None and hasattr(Qt, "ColorScheme"):
            if scheme == Qt.ColorScheme.Dark:
                qt_dark = True
            elif scheme == Qt.ColorScheme.Light:
                qt_dark = False
        is_dark = resolve_is_dark("system", qt_dark)
        self._apply_theme(is_dark)

    def _apply_theme(self, is_dark: bool) -> None:
        self._is_dark = is_dark
        self._palette = get_palette(is_dark)
        p = self._palette

        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(build_stylesheet(p))

        self._drop_zone.apply_theme(p)
        self._new_task_icon_lbl.setPixmap(
            make_ui_icon("camera", p.accent_soft_text if p.is_dark else p.accent, 16).pixmap(16, 16)
        )
        self._recent_icon_lbl.setPixmap(
            make_ui_icon("list", p.accent_soft_text if p.is_dark else p.accent, 16).pixmap(16, 16)
        )
        self._paste_btn.setIcon(make_ui_icon("clipboard", p.text_secondary, 15))
        self._browse_btn.setIcon(make_ui_icon("folder", p.text_secondary, 15))
        self._send_btn.setIcon(make_ui_icon("send", p.accent_text, 15))
        self._update_btn.setIcon(make_ui_icon("update", "#FFFFFF", 13))
        self._pin_btn.setIcon(
            make_ui_icon("pin", p.accent_soft_text if self._pin_btn.isChecked() else p.text_secondary, 14)
        )
        self._settings_btn.setIcon(make_ui_icon("settings", p.text_secondary, 14))
        self._recent_empty.setStyleSheet(f"font-size: 12px; color: {p.text_muted}; padding: 14px 4px;")

        self._refresh_mode_badge()
        self._refresh_status_style()
        for card in self._recent_cards:
            card.apply_theme(p)
        self._refresh_tray_menu_icons()

        if self.isVisible():
            apply_windows_titlebar_theme(int(self.winId()), p.is_dark)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        apply_windows_titlebar_theme(int(self.winId()), self._is_dark)

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(18, 14, 18, 16)
        outer.setSpacing(14)

        # --- Верхняя шапка окна ---
        header = QHBoxLayout()
        header.setSpacing(8)

        app_icon_lbl = QLabel(central)
        app_icon_lbl.setPixmap(self._icon.pixmap(24, 24))
        app_icon_lbl.setFixedSize(26, 26)
        app_icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        title = QLabel(APP_NAME, central)
        title.setObjectName("headerTitle")

        ver_pill = QLabel(f"v{__version__}", central)
        ver_pill.setObjectName("versionPill")

        self._mode_badge = QPushButton("", central)
        self._mode_badge.setIconSize(QSize(13, 13))
        self._mode_badge.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mode_badge.setToolTip("Нажмите, чтобы открыть настройки")
        self._mode_badge.clicked.connect(lambda: self.open_settings())

        self._update_btn = QPushButton("Обновить", central)
        self._update_btn.setObjectName("updateBtn")
        self._update_btn.setIconSize(QSize(13, 13))
        self._update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._update_btn.setToolTip(f"Доступна новая версия «{APP_NAME}»")
        self._update_btn.setVisible(False)
        self._update_btn.clicked.connect(self._on_update_button_clicked)

        self._pin_btn = QPushButton("Поверх окон", central)
        self._pin_btn.setObjectName("headerActionBtn")
        self._pin_btn.setCheckable(True)
        self._pin_btn.setChecked(self._config.always_on_top)
        self._pin_btn.setIconSize(QSize(14, 14))
        self._pin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pin_btn.toggled.connect(self._on_pin_toggled)

        self._settings_btn = QPushButton("Настройки", central)
        self._settings_btn.setObjectName("headerActionBtn")
        self._settings_btn.setIconSize(QSize(14, 14))
        self._settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._settings_btn.clicked.connect(lambda: self.open_settings())

        header.addWidget(app_icon_lbl)
        header.addWidget(title)
        header.addWidget(ver_pill)
        header.addSpacing(4)
        header.addWidget(self._mode_badge)
        header.addWidget(self._update_btn)
        header.addStretch(1)
        header.addWidget(self._pin_btn)
        header.addWidget(self._settings_btn)
        outer.addLayout(header)

        # --- Основная двухколоночная область ---
        columns = QHBoxLayout()
        columns.setSpacing(14)

        # Левая колонка: создание задачи по скриншоту
        left_card = QFrame(central)
        left_card.setObjectName("panelCard")
        left_layout = QVBoxLayout(left_card)
        left_layout.setContentsMargins(16, 14, 16, 16)
        left_layout.setSpacing(11)

        left_title_row = QHBoxLayout()
        left_title_row.setSpacing(7)
        self._new_task_icon_lbl = QLabel(left_card)
        left_title = QLabel("Новая задача по скриншоту", left_card)
        left_title.setObjectName("sectionTitle")
        left_title_row.addWidget(self._new_task_icon_lbl)
        left_title_row.addWidget(left_title)
        left_title_row.addStretch(1)
        left_layout.addLayout(left_title_row)

        self._drop_zone = DropZoneWidget(self._palette, left_card)
        self._drop_zone.image_selected.connect(self._on_image_ready)
        self._drop_zone.image_error.connect(self._show_error_status)
        self._drop_zone.cleared.connect(self._update_send_button)
        left_layout.addWidget(self._drop_zone, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self._paste_btn = QPushButton("Вставить из буфера (Ctrl+V)", left_card)
        self._paste_btn.setObjectName("secondaryBtn")
        self._paste_btn.setIconSize(QSize(15, 15))
        self._paste_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._paste_btn.clicked.connect(lambda: self.paste_from_clipboard(force_send=False))

        self._browse_btn = QPushButton("Выбрать файл", left_card)
        self._browse_btn.setObjectName("secondaryBtn")
        self._browse_btn.setIconSize(QSize(15, 15))
        self._browse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._browse_btn.clicked.connect(self._drop_zone.browse_file)

        btn_row.addWidget(self._paste_btn, 1)
        btn_row.addWidget(self._browse_btn, 0)
        left_layout.addLayout(btn_row)

        self._comment_edit = CommentEdit(left_card)
        self._comment_edit.setPlaceholderText(
            "Короткий комментарий (необязательно). Ctrl+Enter — отправить"
        )
        self._comment_edit.setFixedHeight(74)
        self._comment_edit.send_requested.connect(self.send_current)
        self._comment_edit.image_pasted.connect(self._accept_pasted_image)
        self._comment_edit.image_error.connect(self._show_error_status)
        left_layout.addWidget(self._comment_edit)

        self._auto_send_cb = QCheckBox(
            "Автоотправка сразу при вставке / перетаскивании", left_card
        )
        self._auto_send_cb.setChecked(self._config.auto_send_on_paste)
        self._auto_send_cb.toggled.connect(self._on_auto_send_toggled)
        left_layout.addWidget(self._auto_send_cb)

        self._auto_link_cb = QCheckBox(
            "AI сам выбирает связь (подзадача / связанная / новая)", left_card
        )
        self._auto_link_cb.setChecked(self._config.auto_link_tasks)
        self._auto_link_cb.setToolTip(
            "Сравнивает скриншот с вашими открытыми задачами Битрикс24 и при явной связи "
            "создаёт подзадачу (PARENT_ID) или зависимую задачу (DEPENDS_ON)."
        )
        self._auto_link_cb.toggled.connect(self._on_auto_link_toggled)
        left_layout.addWidget(self._auto_link_cb)

        self._send_btn = QPushButton("Отправить во входящие", left_card)
        self._send_btn.setObjectName("primaryBtn")
        self._send_btn.setIconSize(QSize(15, 15))
        self._send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._send_btn.setEnabled(False)
        self._send_btn.clicked.connect(self.send_current)
        left_layout.addWidget(self._send_btn)

        self._progress_bar = QProgressBar(left_card)
        self._progress_bar.setRange(0, 0)
        self._progress_bar.setVisible(False)
        left_layout.addWidget(self._progress_bar)

        self._status_label = QLabel("Готово. Сделайте скриншот (Win+Shift+S) и нажмите Ctrl+V.", left_card)
        self._status_label.setWordWrap(True)
        left_layout.addWidget(self._status_label)

        columns.addWidget(left_card, 3)

        # Правая колонка: последние отправленные задачи
        right_card = QFrame(central)
        right_card.setObjectName("panelCard")
        right_card.setMinimumWidth(275)
        right_layout = QVBoxLayout(right_card)
        right_layout.setContentsMargins(14, 14, 14, 14)
        right_layout.setSpacing(10)

        right_header = QHBoxLayout()
        right_header.setSpacing(7)
        self._recent_icon_lbl = QLabel(right_card)
        recent_title = QLabel("Последние задачи", right_card)
        recent_title.setObjectName("sectionTitle")
        self._count_badge = QLabel("0", right_card)
        self._count_badge.setObjectName("countBadge")
        right_header.addWidget(self._recent_icon_lbl)
        right_header.addWidget(recent_title)
        right_header.addStretch(1)
        right_header.addWidget(self._count_badge)
        right_layout.addLayout(right_header)

        scroll = QScrollArea(right_card)
        scroll.setObjectName("recentScroll")
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.viewport().setObjectName("recentViewport")
        scroll.viewport().setAutoFillBackground(False)

        self._recent_container = QWidget(scroll)
        self._recent_container.setObjectName("recentContainer")
        self._recent_container.setAutoFillBackground(False)
        self._recent_layout = QVBoxLayout(self._recent_container)
        self._recent_layout.setContentsMargins(0, 0, 4, 0)
        self._recent_layout.setSpacing(9)

        self._recent_empty = QLabel(
            "В этой сессии пока нет отправленных задач.\n\n"
            "Сделайте скриншот и нажмите Ctrl+V — задача появится здесь со ссылкой.",
            self._recent_container,
        )
        self._recent_empty.setWordWrap(True)
        self._recent_empty.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._recent_layout.addWidget(self._recent_empty)
        self._recent_layout.addStretch(1)
        scroll.setWidget(self._recent_container)
        right_layout.addWidget(scroll, 1)

        columns.addWidget(right_card, 2)
        outer.addLayout(columns, 1)

    def _setup_shortcuts(self) -> None:
        paste_shortcut = QShortcut(QKeySequence.StandardKey.Paste, self)
        paste_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        paste_shortcut.activated.connect(self._on_global_paste_shortcut)

        send_shortcut = QShortcut(QKeySequence("Ctrl+Return"), self)
        send_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        send_shortcut.activated.connect(self.send_current)

        send_num_shortcut = QShortcut(QKeySequence("Ctrl+Enter"), self)
        send_num_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        send_num_shortcut.activated.connect(self.send_current)

    def _setup_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self._tray = None
            return

        self._tray = QSystemTrayIcon(self._icon, self)
        self._tray.setToolTip(f"{APP_NAME} v{__version__}")

        menu = QMenu(self)
        self._act_open = QAction(f"Открыть {APP_NAME}", self)
        self._act_open.triggered.connect(self.restore_window)

        self._act_paste_send = QAction("Вставить из буфера и отправить", self)
        self._act_paste_send.triggered.connect(lambda: self.paste_from_clipboard(force_send=True))

        self._act_settings = QAction("Настройки", self)
        self._act_settings.triggered.connect(lambda: (self.restore_window(), self.open_settings()))

        self._act_check_update = QAction("Проверить обновления", self)
        self._act_check_update.triggered.connect(lambda: (self.restore_window(), self.open_settings(tab_index=3)))

        self._act_quit = QAction("Выход", self)
        self._act_quit.triggered.connect(self.quit_app)

        menu.addAction(self._act_open)
        menu.addAction(self._act_paste_send)
        menu.addAction(self._act_settings)
        menu.addAction(self._act_check_update)
        menu.addSeparator()
        menu.addAction(self._act_quit)

        self._tray_menu = menu
        self._tray.setContextMenu(menu)
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.show()

    def _refresh_tray_menu_icons(self) -> None:
        if self._tray is None:
            return
        c = self._palette.text_secondary
        self._act_open.setIcon(make_ui_icon("open_window", c, 15))
        self._act_paste_send.setIcon(make_ui_icon("clipboard", c, 15))
        self._act_settings.setIcon(make_ui_icon("settings", c, 15))
        self._act_check_update.setIcon(make_ui_icon("update", c, 15))
        self._act_quit.setIcon(make_ui_icon("quit", c, 15))

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.restore_window()

    def restore_window(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()
        apply_windows_titlebar_theme(int(self.winId()), self._is_dark)

    def quit_app(self) -> None:
        self._is_quitting = True
        self._save_geometry()
        for worker in (
            self._send_worker,
            self._warmup_worker,
            self._update_check_worker,
            self._update_download_worker,
        ):
            if worker is not None and worker.isRunning():
                worker.wait(2000)
        if self._tray is not None:
            self._tray.hide()
        QApplication.quit()

    def _restore_geometry(self) -> None:
        b64 = (self._config.window_geometry_b64 or "").strip()
        if not b64:
            return
        try:
            ok = self.restoreGeometry(QByteArray(base64.b64decode(b64)))
            if not ok or self.width() < 620 or self.height() < 500:
                self.resize(780, 620)
        except Exception:
            self.resize(780, 620)

    def _save_geometry(self) -> None:
        raw = bytes(self.saveGeometry().data())
        self._config.window_geometry_b64 = base64.b64encode(raw).decode("ascii")
        try:
            save_config(self._config)
        except OSError:
            pass

    def _apply_always_on_top(self, enabled: bool, initial: bool = False) -> None:
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
        if not initial and was_visible:
            self.show()
            apply_windows_titlebar_theme(int(self.winId()), self._is_dark)

    def _on_pin_toggled(self, checked: bool) -> None:
        self._config.always_on_top = checked
        save_config(self._config)
        self._pin_btn.setIcon(
            make_ui_icon(
                "pin",
                self._palette.accent_soft_text if checked else self._palette.text_secondary,
                14,
            )
        )
        self._apply_always_on_top(checked)

    def _on_auto_send_toggled(self, checked: bool) -> None:
        self._config.auto_send_on_paste = checked
        save_config(self._config)

    def _on_auto_link_toggled(self, checked: bool) -> None:
        self._config.auto_link_tasks = checked
        save_config(self._config)
        if checked:
            self._warmup_active_tasks()

    def _warmup_active_tasks(self) -> None:
        if (
            self._config.delivery_mode != "webhook"
            or not self._config.auto_link_tasks
            or not self._config.bitrix_webhook_url.strip()
        ):
            return
        if self._warmup_worker is not None and self._warmup_worker.isRunning():
            return
        self._warmup_worker = ActiveTasksWarmupWorker(
            self._config.bitrix_webhook_url,
            self._config.auto_link_max_tasks,
            self,
        )
        self._warmup_worker.start()

    def _refresh_mode_badge(self) -> None:
        missing = validate_ready_for_send(self._config)
        p = self._palette
        if missing:
            self._mode_badge.setObjectName("modeBadgeWarn")
            self._mode_badge.setText("Нужна настройка")
            self._mode_badge.setIcon(make_ui_icon("warning", p.warn_text, 13))
        elif self._config.delivery_mode == "webhook":
            self._mode_badge.setObjectName("modeBadgeOk")
            self._mode_badge.setText("Вебхук")
            self._mode_badge.setIcon(make_ui_icon("webhook", p.accent_soft_text, 13))
        else:
            self._mode_badge.setObjectName("modeBadgeEmail")
            self._mode_badge.setText("Почта")
            self._mode_badge.setIcon(make_ui_icon("mail", p.success, 13))
        self._mode_badge.style().unpolish(self._mode_badge)
        self._mode_badge.style().polish(self._mode_badge)

    def _on_global_paste_shortcut(self) -> None:
        clipboard = QApplication.clipboard()
        mime = clipboard.mimeData()
        has_img = False
        if mime is not None:
            if mime.hasImage():
                has_img = True
            elif mime.hasUrls():
                has_img = any(
                    u.isLocalFile() and Path(u.toLocalFile()).suffix.lower() in IMAGE_EXTENSIONS
                    for u in mime.urls()
                )

        if has_img:
            self.paste_from_clipboard(force_send=False)
            return

        focus = QApplication.focusWidget()
        if isinstance(focus, (QLineEdit, QPlainTextEdit)):
            focus.paste()
            return

        self._show_error_status("В буфере обмена нет изображения.")

    def paste_from_clipboard(self, force_send: bool = False) -> None:
        clipboard = QApplication.clipboard()
        try:
            prepared = _extract_image_from_mimedata(clipboard.mimeData())
        except Exception as exc:
            self._show_error_status(str(exc))
            return

        if prepared is None:
            msg = "В буфере обмена нет скриншота. Сделайте снимок экрана (Win+Shift+S) и попробуйте снова."
            self._show_error_status(msg)
            if force_send and self._tray is not None and self._config.show_notifications:
                self._tray.showMessage(APP_NAME, msg, QSystemTrayIcon.MessageIcon.Warning, 3500)
            return

        self._accept_pasted_image(prepared, force_send=force_send)

    def _accept_pasted_image(self, prepared: PreparedImage, force_send: bool = False) -> None:
        self._drop_zone.set_image(prepared)
        self._warmup_active_tasks()
        self._on_image_ready(prepared, force_send=force_send)

    def _on_image_ready(self, _prepared: PreparedImage, force_send: bool = False) -> None:
        self._update_send_button()
        self._show_neutral_status("Скриншот добавлен. Можно дописать комментарий или сразу отправить.")
        if (force_send or self._config.auto_send_on_paste) and not self._is_busy():
            self.send_current()

    def _is_busy(self) -> bool:
        return self._send_worker is not None and self._send_worker.isRunning()

    def _update_send_button(self) -> None:
        has_image = self._drop_zone.current_image() is not None
        self._send_btn.setEnabled(has_image and not self._is_busy())

    def _refresh_status_style(self) -> None:
        p = self._palette
        if self._status_kind == "success":
            self._status_label.setStyleSheet(f"font-size: 12px; color: {p.success}; font-weight: 500;")
        elif self._status_kind == "error":
            self._status_label.setStyleSheet(f"font-size: 12px; color: {p.danger};")
        else:
            self._status_label.setStyleSheet(f"font-size: 12px; color: {p.text_secondary};")

    def _show_neutral_status(self, text: str) -> None:
        self._status_kind = "neutral"
        self._refresh_status_style()
        self._status_label.setText(text)

    def _show_success_status(self, text: str) -> None:
        self._status_kind = "success"
        self._refresh_status_style()
        self._status_label.setText(text)

    def _show_error_status(self, text: str) -> None:
        self._status_kind = "error"
        self._refresh_status_style()
        self._status_label.setText(text)

    def _check_updates_silently(self) -> None:
        if (
            not self._config.auto_check_updates
            or not self._config.update_repo.strip()
        ):
            return
        if self._update_check_worker is not None and self._update_check_worker.isRunning():
            return

        self._update_check_worker = UpdateCheckWorker(self._config, self)
        self._update_check_worker.checked.connect(self._on_silent_update_checked)
        self._update_check_worker.failed.connect(lambda _err: None)
        self._update_check_worker.start()

    def _on_silent_update_checked(self, info: UpdateInfo) -> None:
        if not info.has_update:
            self._available_update = None
            self._update_btn.setVisible(False)
            return

        self._available_update = info
        self._update_btn.setText(f"Обновить v{info.latest_version}")
        self._update_btn.setToolTip(
            f"Доступна новая версия {info.latest_version} (текущая {info.current_version}). "
            "Нажмите для установки без потери настроек."
        )
        self._update_btn.setVisible(True)
        if self._tray is not None and self._config.show_notifications:
            self._tray.showMessage(
                f"{APP_NAME} — доступно обновление v{info.latest_version}",
                "Нажмите «Обновить» в окне программы. Настройки сохранятся.",
                QSystemTrayIcon.MessageIcon.Information,
                4500,
            )

    def _on_update_button_clicked(self) -> None:
        if self._available_update is None:
            self.open_settings(tab_index=3)
            return
        self._start_update_flow(self._available_update)

    def _start_update_flow(self, info: UpdateInfo) -> None:
        if self._update_download_worker is not None and self._update_download_worker.isRunning():
            return

        notes = info.release_notes.strip()
        if len(notes) > 400:
            notes = notes[:397] + "..."
        details = f"\n\nЧто нового:\n{notes}" if notes else ""

        answer = QMessageBox.question(
            self,
            f"Обновление — {APP_NAME}",
            f"Доступна новая версия: v{info.latest_version} (установлена v{info.current_version})."
            f"{details}\n\n"
            "Все ваши настройки, ключи и .venv сохранятся автоматически.\n"
            "Скачать и установить сейчас?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        self._update_btn.setEnabled(False)
        self._progress_bar.setVisible(True)
        self._show_neutral_status(f"Скачиваю обновление v{info.latest_version}...")

        self._update_download_worker = UpdateDownloadWorker(info, self._config, self)
        self._update_download_worker.progress.connect(self._show_neutral_status)
        self._update_download_worker.staged.connect(self._on_update_staged)
        self._update_download_worker.failed.connect(self._on_update_download_failed)
        self._update_download_worker.start()

    def _on_update_staged(self, staged: StagedUpdate) -> None:
        self._progress_bar.setVisible(False)
        self._update_btn.setEnabled(True)

        if os.name == "nt":
            try:
                launch_windows_updater(staged, app_dir=get_app_dir(), pid=os.getpid())
            except Exception as exc:
                self._show_error_status(f"Не удалось запустить установщик обновления: {exc}")
                return
            self._show_success_status(
                f"Перезапускаю {APP_NAME} для установки v{staged.version}..."
            )
            QTimer.singleShot(300, self.quit_app)
            return

        try:
            copied = copy_update_files(staged.source_root, get_app_dir())
        except Exception as exc:
            self._show_error_status(f"Ошибка при копировании файлов обновления: {exc}")
            return
        self._update_btn.setVisible(False)
        self._show_success_status(
            f"Обновлено файлов: {len(copied)} (v{staged.version}). Перезапустите приложение."
        )

    def _on_update_download_failed(self, err: str) -> None:
        self._progress_bar.setVisible(False)
        self._update_btn.setEnabled(True)
        self._show_error_status(f"Ошибка обновления: {err}")

    def open_settings(self, tab_index: Optional[int] = None) -> None:
        dialog = SettingsDialog(self._config, self._icon, self._palette, self)
        if tab_index is not None:
            dialog.open_tab(tab_index)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._config = dialog.updated_config()
            self._auto_link_cb.blockSignals(True)
            self._auto_link_cb.setChecked(self._config.auto_link_tasks)
            self._auto_link_cb.blockSignals(False)
            new_dark = resolve_is_dark(self._config.theme_mode, _detect_qt_dark())
            self._apply_theme(new_dark)
            self._warmup_active_tasks()
            pending = dialog.pending_update()
            if pending is not None:
                self._available_update = pending
                self._update_btn.setText(f"Обновить v{pending.latest_version}")
                self._update_btn.setVisible(True)
                self._start_update_flow(pending)
                return
            self._show_neutral_status("Настройки сохранены.")

    def send_current(self) -> None:
        if self._is_busy():
            return

        image = self._drop_zone.current_image()
        if image is None:
            self._show_error_status("Сначала вставьте (Ctrl+V) или перетащите скриншот.")
            return

        missing = validate_ready_for_send(self._config)
        if missing:
            self._show_error_status(missing[0])
            lower_msg = missing[0].lower()
            if any(k in lower_msg for k in ("gemini", "openai", "вкладка «ai»", "модель", "base url")):
                target_tab = 1
            elif any(k in lower_msg for k in ("почт", "smtp", "gmail", "адрес")):
                target_tab = 2
            else:
                target_tab = 0
            self.open_settings(tab_index=target_tab)
            return

        comment = self._comment_edit.toPlainText().strip()
        self._set_sending_state(True, "Подготавливаю отправку...")

        self._send_worker = SendWorker(image, self._config, comment, self)
        self._send_worker.progress.connect(self._show_neutral_status)
        self._send_worker.succeeded.connect(self._on_send_succeeded)
        self._send_worker.failed.connect(self._on_send_failed)
        self._send_worker.start()

    def _set_sending_state(self, busy: bool, status_text: str = "") -> None:
        self._progress_bar.setVisible(busy)
        self._paste_btn.setEnabled(not busy)
        self._browse_btn.setEnabled(not busy)
        self._drop_zone.setEnabled(not busy)
        self._comment_edit.setEnabled(not busy)
        self._update_send_button()
        if status_text:
            self._show_neutral_status(status_text)

    def _on_send_succeeded(self, result: TaskResult) -> None:
        self._set_sending_state(False)
        self._drop_zone.clear_image()
        self._comment_edit.clear()
        self._update_send_button()

        if result.mode == "webhook":
            if result.relation_type == "subtask" and result.relation_task_id and result.task_id:
                label = f"Подзадача #{result.task_id} (к #{result.relation_task_id})"
            elif result.relation_type == "related" and result.relation_task_id and result.task_id:
                label = f"Задача #{result.task_id} (связана с #{result.relation_task_id})"
            else:
                label = f"Задача #{result.task_id} создана" if result.task_id else "Задача создана"
        else:
            label = "Отправлено письмом в Битрикс24"

        if result.warnings:
            if result.timings is not None:
                self._show_neutral_status(
                    f"⚠ {label} ({result.timings.total_sec:.1f} с): {result.warnings[0]}"
                )
            else:
                self._show_neutral_status(f"⚠ {label}: {result.warnings[0]}")
        else:
            if result.timings is not None:
                self._show_success_status(
                    f"✓ {label}: {result.title} — {result.timings.format_short()}"
                )
            else:
                self._show_success_status(f"✓ {label}: {result.title}")

        self._prepend_recent_card(result)

        if self._tray is not None and self._config.show_notifications:
            body = result.title
            if result.warnings:
                body += f"\n({result.warnings[0]})"
            self._tray.showMessage(
                f"{APP_NAME} — {label}",
                body,
                QSystemTrayIcon.MessageIcon.Information,
                4000,
            )

    def _on_send_failed(self, err: str) -> None:
        self._set_sending_state(False)
        self._show_error_status(err)
        if self._tray is not None and self._config.show_notifications and not self.isActiveWindow():
            self._tray.showMessage(
                f"{APP_NAME} — ошибка отправки",
                err[:200],
                QSystemTrayIcon.MessageIcon.Warning,
                5000,
            )

    def _prepend_recent_card(self, result: TaskResult) -> None:
        if self._recent_empty.isVisible():
            self._recent_empty.setVisible(False)

        card = RecentTaskCard(result, self._palette, self._recent_container)
        self._recent_cards.insert(0, card)
        self._recent_layout.insertWidget(0, card)

        # Храним последние 20 карточек
        while len(self._recent_cards) > 20:
            old = self._recent_cards.pop()
            self._recent_layout.removeWidget(old)
            old.deleteLater()

        self._count_badge.setText(str(len(self._recent_cards)))

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._save_geometry()
        if not self._is_quitting and self._config.minimize_to_tray and self._tray is not None:
            event.ignore()
            self.hide()
            if not self._tray_hint_shown and self._config.show_notifications:
                self._tray_hint_shown = True
                self._tray.showMessage(
                    APP_NAME,
                    "Приложение свёрнуто в трей. Щёлкните по иконке, чтобы открыть снова.",
                    QSystemTrayIcon.MessageIcon.Information,
                    3000,
                )
            return

        for worker in (
            self._send_worker,
            self._warmup_worker,
            self._update_check_worker,
            self._update_download_worker,
        ):
            if worker is not None and worker.isRunning():
                worker.wait(2000)
        if self._tray is not None:
            self._tray.hide()
        event.accept()


def run() -> int:
    """Точка входа графического приложения."""
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setQuitOnLastWindowClosed(False)

    icon = load_app_icon()
    app.setWindowIcon(icon)

    window = MainWindow(icon)
    window.show()
    return app.exec()
