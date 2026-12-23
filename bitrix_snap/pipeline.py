"""Оркестратор пайплайна: скриншот → Gemini AI → задача в Битрикс24 (вебхук или почта)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Literal, Optional

from .ai_analyzer import analyze_screenshot
from .bitrix_webhook import BitrixWebhookClient
from .config import AppConfig, validate_ready_for_send
from .email_sender import send_task_email
from .image_utils import PreparedImage


@dataclass
class TaskResult:
    """Результат отправки задачи в Битрикс24."""

    title: str
    description: str
    mode: Literal["webhook", "email"]
    task_id: Optional[str] = None
    task_url: Optional[str] = None
    warnings: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=lambda: datetime.now().strftime("%H:%M"))


def process_screenshot_to_task(
    image: PreparedImage,
    config: AppConfig,
    user_comment: str = "",
    on_progress: Optional[Callable[[str], None]] = None,
) -> TaskResult:
    """Выполняет полный цикл создания задачи из скриншота."""
    missing = validate_ready_for_send(config)
    if missing:
        raise ValueError("\n".join(missing))

    if on_progress:
        on_progress("Анализирую скриншот с помощью Gemini...")

    draft = analyze_screenshot(image=image, config=config, user_comment=user_comment)

    if config.delivery_mode == "webhook":
        if on_progress:
            status = (
                "Загружаю скриншот и создаю задачу в Битрикс24..."
                if config.attach_screenshot
                else "Создаю задачу в Битрикс24..."
            )
            on_progress(status)
        client = BitrixWebhookClient(config.bitrix_webhook_url)
        return client.create_task(
            draft=draft,
            image=image,
            config=config,
            user_comment=user_comment,
        )

    if on_progress:
        on_progress("Отправляю задачу письмом на адрес Битрикс24...")
    return send_task_email(
        draft=draft,
        image=image,
        config=config,
        user_comment=user_comment,
    )
