"""Оркестратор пайплайна: параллельная загрузка на Диск, контекст открытых задач, AI и создание задачи."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Literal, Optional

import requests

from .ai_analyzer import analyze_screenshot
from .bitrix_webhook import BitrixError, BitrixWebhookClient, ExistingTask
from .config import AppConfig, validate_ready_for_send
from .email_sender import send_task_email
from .image_utils import PreparedImage


@dataclass(frozen=True)
class StageTimings:
    """Время выполнения этапов создания задачи (в секундах)."""

    total_sec: float
    ai_sec: float
    disk_sec: Optional[float] = None
    task_sec: Optional[float] = None
    email_sec: Optional[float] = None
    tasks_sec: Optional[float] = None
    parallel_disk: bool = False

    def format_short(self) -> str:
        """Форматирует компактную строку с общим временем и разбивкой по этапам."""
        parts: list[str] = []
        if self.tasks_sec is not None and self.tasks_sec >= 0.05:
            parts.append(f"Контекст {self.tasks_sec:.1f} с")
        parts.append(f"AI {self.ai_sec:.1f} с")
        if self.disk_sec is not None:
            suffix = " пар." if self.parallel_disk else ""
            parts.append(f"Диск {self.disk_sec:.1f} с{suffix}")
        if self.task_sec is not None:
            parts.append(f"Задача {self.task_sec:.1f} с")
        if self.email_sec is not None:
            parts.append(f"Почта {self.email_sec:.1f} с")
        return f"{self.total_sec:.1f} с ({' • '.join(parts)})"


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
    timings: Optional[StageTimings] = None
    relation_type: Literal["new", "subtask", "related"] = "new"
    relation_task_id: Optional[int] = None
    relation_task_title: Optional[str] = None
    relation_task_url: Optional[str] = None
    relation_reason: Optional[str] = None


def _fetch_existing_tasks_safe(
    client: BitrixWebhookClient,
    config: AppConfig,
) -> tuple[list[ExistingTask], Optional[float]]:
    if not config.auto_link_tasks:
        return [], None
    t0 = time.perf_counter()
    try:
        tasks = client.list_active_tasks(limit=config.auto_link_max_tasks)
    except (BitrixError, requests.RequestException):
        tasks = []
    return tasks, time.perf_counter() - t0


def process_screenshot_to_task(
    image: PreparedImage,
    config: AppConfig,
    user_comment: str = "",
    on_progress: Optional[Callable[[str], None]] = None,
) -> TaskResult:
    """Выполняет полный цикл создания задачи из скриншота с AI-подбором связей и параллельным Диском."""
    missing = validate_ready_for_send(config)
    if missing:
        raise ValueError("\n".join(missing))

    t_total = time.perf_counter()

    if config.delivery_mode == "webhook":
        client = BitrixWebhookClient(config.bitrix_webhook_url)

        if config.attach_screenshot:
            if on_progress:
                msg = (
                    "Анализирую скриншот, подбираю связь и загружаю на Диск..."
                    if config.auto_link_tasks
                    else "Анализирую скриншот и загружаю его на Диск Битрикс24..."
                )
                on_progress(msg)

            def _run_disk():
                t0 = time.perf_counter()
                try:
                    file_id = client.upload_screenshot(
                        image=image,
                        user_id=client.info.user_id,
                        folder_name=config.disk_folder_name,
                    )
                    return file_id, None, time.perf_counter() - t0
                except (BitrixError, requests.RequestException) as exc:
                    warn = (
                        f"Скриншот не удалось прикрепить (задача создана без вложения): {exc}"
                    )
                    return None, warn, time.perf_counter() - t0

            def _run_ai_with_context():
                existing_tasks, tasks_sec = _fetch_existing_tasks_safe(client, config)
                t0 = time.perf_counter()
                draft_res = analyze_screenshot(
                    image=image,
                    config=config,
                    user_comment=user_comment,
                    existing_tasks=existing_tasks,
                )
                return draft_res, existing_tasks, tasks_sec, time.perf_counter() - t0

            executor = ThreadPoolExecutor(max_workers=2)
            ai_failed = False
            try:
                disk_future = executor.submit(_run_disk)
                ai_future = executor.submit(_run_ai_with_context)
                try:
                    draft, existing_tasks, tasks_sec, ai_sec = ai_future.result()
                except Exception:
                    ai_failed = True
                    executor.shutdown(wait=False, cancel_futures=True)
                    raise
                disk_file_id, upload_warning, disk_sec = disk_future.result()
            finally:
                if not ai_failed:
                    executor.shutdown(wait=True)

            if on_progress:
                on_progress("Создаю задачу в Битрикс24...")

            t_task = time.perf_counter()
            result = client.create_task(
                draft=draft,
                image=image,
                config=config,
                user_comment=user_comment,
                preuploaded_disk_file_id=disk_file_id,
                skip_upload=True,
                extra_warnings=[upload_warning] if upload_warning else None,
                existing_tasks=existing_tasks,
            )
            task_sec = time.perf_counter() - t_task
            result.timings = StageTimings(
                total_sec=time.perf_counter() - t_total,
                ai_sec=ai_sec,
                disk_sec=disk_sec,
                task_sec=task_sec,
                tasks_sec=tasks_sec,
                parallel_disk=True,
            )
            return result

        if on_progress:
            on_progress(
                "Анализирую скриншот и подбираю связь..."
                if config.auto_link_tasks
                else "Анализирую скриншот..."
            )
        existing_tasks, tasks_sec = _fetch_existing_tasks_safe(client, config)
        t_ai = time.perf_counter()
        draft = analyze_screenshot(
            image=image,
            config=config,
            user_comment=user_comment,
            existing_tasks=existing_tasks,
        )
        ai_sec = time.perf_counter() - t_ai

        if on_progress:
            on_progress("Создаю задачу в Битрикс24...")
        t_task = time.perf_counter()
        result = client.create_task(
            draft=draft,
            image=image,
            config=config,
            user_comment=user_comment,
            existing_tasks=existing_tasks,
        )
        task_sec = time.perf_counter() - t_task
        result.timings = StageTimings(
            total_sec=time.perf_counter() - t_total,
            ai_sec=ai_sec,
            task_sec=task_sec,
            tasks_sec=tasks_sec,
            parallel_disk=False,
        )
        return result

    if on_progress:
        on_progress("Анализирую скриншот...")
    t_ai = time.perf_counter()
    draft = analyze_screenshot(image=image, config=config, user_comment=user_comment)
    ai_sec = time.perf_counter() - t_ai

    if on_progress:
        on_progress("Отправляю задачу письмом на адрес Битрикс24...")
    t_email = time.perf_counter()
    result = send_task_email(
        draft=draft,
        image=image,
        config=config,
        user_comment=user_comment,
    )
    email_sec = time.perf_counter() - t_email
    result.timings = StageTimings(
        total_sec=time.perf_counter() - t_total,
        ai_sec=ai_sec,
        email_sec=email_sec,
    )
    return result
