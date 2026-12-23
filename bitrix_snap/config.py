"""Конфигурация «Задачника»: загрузка, сохранение и проверка готовности."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, ValidationError

from . import DEFAULT_UPDATE_REPO

DEFAULT_TASK_EMAIL = ""

GEMINI_MODELS: list[tuple[str, str]] = [
    ("gemini-4-hydrogen", "Gemini 4 Hydrogen (рекомендуется)"),
    ("gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite (быстрее и дешевле)"),
    ("gemini-4-neon", "Gemini 4 Neon (максимум точности)"),
]

OPENAI_PRESETS: list[tuple[str, str, str, str]] = [
    ("proxyapi", "ProxyAPI (РФ, без VPN)", "https://api.proxyapi.ru/openai/v1", "gpt-4o-mini"),
    ("vsegpt", "VseGPT (РФ, без VPN)", "https://api.vsegpt.ru/v1", "openai/gpt-4o-mini"),
    ("openrouter", "OpenRouter", "https://openrouter.ai/api/v1", "openai/gpt-4o-mini"),
    ("openai", "OpenAI напрямую", "https://api.openai.com/v1", "gpt-4o-mini"),
    ("vibecode", "Bitrix24 Вайбкод (если включён)", "https://vibecode.bitrix24.tech/v1", "bitrix/bitrixgpt-5.5"),
    ("custom", "Свой OpenAI-совместимый URL", "", ""),
]

THEME_MODES: list[tuple[str, str]] = [
    ("system", "Как в Windows (авто)"),
    ("light", "Светлая"),
    ("dark", "Тёмная"),
]


class AppConfig(BaseModel):
    """Настройки приложения «Задачник»."""

    delivery_mode: Literal["webhook", "email"] = "webhook"

    # Bitrix24 Incoming Webhook
    bitrix_webhook_url: str = ""
    bitrix_responsible_id: str = ""
    bitrix_group_id: str = ""
    bitrix_group_name: str = ""
    attach_screenshot: bool = True
    disk_folder_name: str = "Скриншоты для задач"
    auto_deadline: bool = True
    default_tags: str = ""
    auto_link_tasks: bool = True
    auto_link_max_tasks: int = 40

    # AI Provider
    ai_provider: Literal["gemini", "openai_compat"] = "gemini"

    # Gemini AI
    gemini_api_key: str = ""
    gemini_model: str = "gemini-4-hydrogen"
    gemini_proxy: str = ""
    gemini_base_url: str = ""

    # OpenAI-compatible AI (ProxyAPI / VseGPT / OpenRouter / Vibe API)
    openai_base_url: str = "https://api.proxyapi.ru/openai/v1"
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    openai_proxy: str = ""

    custom_prompt_instructions: str = ""

    # Email fallback (Gmail SMTP -> Битрикс24)
    bitrix_task_email: str = DEFAULT_TASK_EMAIL
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 465
    smtp_use_ssl: bool = True
    smtp_username: str = ""
    smtp_password: str = ""

    # Auto-update (public or private GitHub Releases)
    update_repo: str = DEFAULT_UPDATE_REPO
    github_token: str = ""
    auto_check_updates: bool = True

    # UI preferences
    theme_mode: Literal["system", "light", "dark"] = "system"
    layout_version: int = 1
    always_on_top: bool = False
    auto_send_on_paste: bool = False
    minimize_to_tray: bool = True
    show_notifications: bool = True
    window_geometry_b64: str = ""

    model_config = {"extra": "ignore"}


def get_config_path() -> Path:
    """Возвращает путь к файлу конфигурации (путь сохранён для совместимости с v1.1.0)."""
    env_path = os.environ.get("BITRIXSNAP_CONFIG_PATH", "").strip()
    if env_path:
        return Path(env_path)

    if os.name == "nt":
        appdata = os.environ.get("APPDATA", "").strip()
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return base / "BitrixSnap" / "config.json"

    xdg_config = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg_config) if xdg_config else Path.home() / ".config"
    return base / "bitrixsnap" / "config.json"


def load_config(path: Optional[Path] = None) -> AppConfig:
    """Загружает конфигурацию. При отсутствии или повреждении файла возвращает значения по умолчанию."""
    target = path or get_config_path()
    if not target.exists():
        return AppConfig()

    try:
        raw_text = target.read_text(encoding="utf-8")
        data = json.loads(raw_text)
        if not isinstance(data, dict):
            return AppConfig()
        return AppConfig.model_validate(data)
    except (OSError, json.JSONDecodeError, ValidationError):
        return AppConfig()


def save_config(config: AppConfig, path: Optional[Path] = None) -> Path:
    """Атомарно сохраняет конфигурацию на диск."""
    target = path or get_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)

    payload = json.dumps(config.model_dump(), ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name != "nt":
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return target


def validate_ready_for_send(config: AppConfig) -> list[str]:
    """Проверяет, заполнены ли обязательные поля для отправки задачи."""
    errors: list[str] = []

    if config.ai_provider == "openai_compat":
        if not config.openai_base_url.strip():
            errors.append(
                "Не указан Base URL OpenAI-совместимого API (вкладка «AI»)."
            )
        if not config.openai_api_key.strip():
            errors.append(
                "Не указан API-ключ OpenAI-совместимого сервиса (вкладка «AI»)."
            )
        if not config.openai_model.strip():
            errors.append(
                "Не указана модель OpenAI-совместимого сервиса (вкладка «AI»)."
            )
    else:
        if not config.gemini_api_key.strip():
            errors.append("Не указан API-ключ Google Gemini (вкладка «AI»).")

    if config.delivery_mode == "webhook":
        if not config.bitrix_webhook_url.strip():
            errors.append(
                "Не указан URL входящего вебхука Битрикс24 (вкладка «Битрикс24»)."
            )
    elif config.delivery_mode == "email":
        if not config.bitrix_task_email.strip():
            errors.append(
                "Не указан спец-адрес Битрикс24 для задач (вкладка «Почта (запасной)»)."
            )
        if not config.smtp_host.strip():
            errors.append(
                "Не указан SMTP-сервер (вкладка «Почта (запасной)»)."
            )
        if not config.smtp_username.strip():
            errors.append(
                "Не указан e-mail отправителя Gmail (вкладка «Почта (запасной)»)."
            )
        if not config.smtp_password.strip():
            errors.append(
                "Не указан пароль приложения Gmail (вкладка «Почта (запасной)»)."
            )

    return errors
